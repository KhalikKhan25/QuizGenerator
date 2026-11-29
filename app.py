from flask import Flask, abort, render_template, request, jsonify, send_file, send_from_directory, url_for
import requests
import PyPDF2
import io
import json
import os
import random
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dotenv import load_dotenv
from fpdf import FPDF

load_dotenv()
app = Flask(__name__, static_folder=None)

api_key = os.getenv("GROQ_API_KEY")
database_url = os.getenv("DATABASE_URL")
if os.getenv("VERCEL") and not database_url:
    raise RuntimeError("DATABASE_URL is required on Vercel to persist shareable quizzes.")

groq_url = "https://api.groq.com/openai/v1/chat/completions"
groq_model = "openai/gpt-oss-20b"
database_path = os.path.join(app.instance_path, "quizzes.db")

quiz_response_format = {
    "type": "json_schema",
    "json_schema": {
        "name": "generated_quiz",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "options": {
                                "type": "object",
                                "properties": {
                                    "a": {"type": "string"},
                                    "b": {"type": "string"},
                                    "c": {"type": "string"},
                                    "d": {"type": "string"},
                                },
                                "required": ["a", "b", "c", "d"],
                                "additionalProperties": False,
                            },
                            "answer": {"type": "string", "enum": ["a", "b", "c", "d"]},
                            "explanation": {"type": "string"},
                        },
                        "required": ["question", "options", "answer", "explanation"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["title", "description", "questions"],
            "additionalProperties": False,
        },
    },
}

# Local SQLite and PDF storage use Flask's instance directory.
instance_dir = os.path.join(app.instance_path, "downloads")
if not os.getenv("VERCEL"):
    os.makedirs(instance_dir, exist_ok=True)


@contextmanager
def database_connection():
    if database_url:
        import psycopg

        connection = psycopg.connect(database_url)
    else:
        connection = sqlite3.connect(database_path)

    try:
        with connection:
            yield connection
    finally:
        connection.close()


def execute_query(connection, query, parameters=()):
    if database_url:
        query = query.replace("?", "%s")
    return connection.execute(query, parameters)


def initialize_database():
    with database_connection() as connection:
        execute_query(
            connection,
            """
            CREATE TABLE IF NOT EXISTS quizzes (
                id TEXT PRIMARY KEY,
                quiz_json TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """,
        )


initialize_database()


def validate_quiz(quiz, num_questions):
    if not isinstance(quiz, dict):
        return "Error: Groq returned quiz data in an invalid format."

    title = quiz.get("title")
    description = quiz.get("description")
    questions = quiz.get("questions")
    if not isinstance(title, str) or not title.strip():
        return "Error: The generated quiz is missing its title."
    if not isinstance(description, str) or not description.strip():
        return "Error: The generated quiz is missing its description."
    if not isinstance(questions, list) or len(questions) != num_questions:
        return f"Error: Groq did not return exactly {num_questions} questions. Please try again."

    validated_questions = []
    option_keys = {"a", "b", "c", "d"}
    for question in questions:
        if not isinstance(question, dict):
            return "Error: Groq returned a malformed question. Please try again."

        question_text = question.get("question")
        options = question.get("options")
        answer = question.get("answer")
        explanation = question.get("explanation")
        if not isinstance(question_text, str) or not question_text.strip():
            return "Error: A generated question is empty. Please try again."
        if not isinstance(options, dict) or set(options) != option_keys:
            return "Error: A generated question does not have four options. Please try again."
        if any(not isinstance(options[key], str) or not options[key].strip() for key in option_keys):
            return "Error: A generated question has an empty option. Please try again."
        if len({options[key].strip().casefold() for key in option_keys}) != 4:
            return "Error: A generated question has duplicate options. Please try again."
        if not isinstance(answer, str) or answer not in option_keys:
            return "Error: A generated question has an invalid answer. Please try again."
        if not isinstance(explanation, str) or not explanation.strip():
            return "Error: A generated question is missing its explanation. Please try again."

        validated_questions.append({
            "question": question_text.strip(),
            "options": {key: options[key].strip() for key in ("a", "b", "c", "d")},
            "answer": answer,
            "explanation": explanation.strip(),
        })

    return {
        "title": title.strip(),
        "description": description.strip(),
        "questions": validated_questions,
    }


def store_quiz(quiz):
    quiz_id = uuid.uuid4().hex
    with database_connection() as connection:
        execute_query(
            connection,
            "INSERT INTO quizzes (id, quiz_json) VALUES (?, ?)",
            (quiz_id, json.dumps(quiz, ensure_ascii=False)),
        )
    return quiz_id


def load_quiz(quiz_id):
    with database_connection() as connection:
        row = execute_query(
            connection,
            "SELECT quiz_json FROM quizzes WHERE id = ?",
            (quiz_id,),
        ).fetchone()
    return json.loads(row[0]) if row else None


def quiz_questions_for_attempt(quiz):
    return [
        {
            "index": index,
            "question": question["question"],
            "options": question["options"],
        }
        for index, question in enumerate(quiz["questions"])
    ]


def format_quiz(quiz):
    lines = [f"Topic: {quiz['title']}", quiz["description"], ""]
    for number, question in enumerate(quiz["questions"], start=1):
        lines.append(f"Question {number}: {question['question']}")
        for key in ("a", "b", "c", "d"):
            lines.append(f"{key}) {question['options'][key]}")
        lines.append("")
    return "\n".join(lines)


def evaluate_attempt(quiz, selected_answers):
    results = []
    score = 0
    for index, question in enumerate(quiz["questions"]):
        selected = selected_answers[f"question_{index}"]
        correct = selected == question["answer"]
        score += int(correct)
        results.append({
            **question,
            "selected_answer": selected,
            "is_correct": correct,
        })

    total = len(results)
    if score == total:
        recommendations = [
            "Excellent work—you answered every question correctly.",
            "Try another quiz to keep practicing.",
        ]
    else:
        recommendations = ["Review the explanations for the questions you missed."]
        recommendations.extend(
            f"Question {index}: {item['question']}"
            for index, item in enumerate(results, start=1)
            if not item["is_correct"]
        )
    return results, score, recommendations


def generate_performance_pdf(topic, results, score, recommendations):
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    regular_font = next(
        (
            path for path in (
                r"C:\Windows\Fonts\arial.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            )
            if os.path.isfile(path)
        ),
        None,
    )
    bold_font = next(
        (
            path for path in (
                r"C:\Windows\Fonts\arialbd.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            )
            if os.path.isfile(path)
        ),
        None,
    )
    if regular_font and bold_font:
        pdf.add_font("QuizSans", fname=regular_font)
        pdf.add_font("QuizSans", style="B", fname=bold_font)
        font_family = "QuizSans"
    else:
        font_family = "Helvetica"

    def write_line(text, style="", size=11):
        pdf.set_font(font_family, style=style, size=size)
        if font_family == "Helvetica":
            text = str(text).encode("latin-1", errors="replace").decode("latin-1")
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(0, 7, str(text))

    write_line("Quiz Performance Report", style="B", size=16)
    write_line(f"Topic: {topic}", style="B", size=12)
    write_line(f"Score: {score} / {len(results)}")
    pdf.ln(3)

    write_line("Recommendations", style="B", size=13)
    for recommendation in recommendations:
        write_line(f"- {recommendation}")
    pdf.ln(3)

    write_line("Question Review", style="B", size=13)
    for number, item in enumerate(results, start=1):
        pdf.ln(2)
        write_line(f"Question {number}: {item['question']}", style="B")
        for option_key, option_text in item["options"].items():
            markers = []
            if option_key == item["answer"]:
                markers.append("Correct answer")
            if option_key == item["selected_answer"]:
                markers.append("Your answer")
            suffix = f" ({', '.join(markers)})" if markers else ""
            write_line(f"{option_key.upper()}) {option_text}{suffix}")
        status = "Correct" if item["is_correct"] else "Incorrect"
        write_line(f"Your answer was {status}.")
        write_line("Explanation:", style="B")
        write_line(item["explanation"])

    return bytes(pdf.output())


def generate_quiz(prompt, num_questions):
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    prompt_text = f"""
    Create exactly {num_questions} clear, specific multiple-choice questions about the
    topic or source material below. For a broad topic, use well-established relevant
    facts. For supplied source material, ground questions and correct answers in it.
    Every question must be independently answerable, have four distinct and plausible
    options, exactly one correct answer, and a concise explanation of why it is correct.
    Avoid generic questions and placeholder options.

    Topic or source material:
    {prompt}
    """
    data = {
        "model": groq_model,
        "messages": [{"role": "user", "content": prompt_text}],
        "response_format": quiz_response_format,
    }

    if not api_key:
        return "Error: GROQ_API_KEY is not configured. Add it to your .env file to generate a quiz."

    for attempt in range(3):
        try:
            response = requests.post(groq_url, headers=headers, json=data, timeout=60)
            response.raise_for_status()
            break
        except requests.exceptions.HTTPError as error:
            status = error.response.status_code if error.response is not None else "unknown"
            if status in (429, 498, 500, 502, 503) and attempt < 2:
                time.sleep((2 ** attempt) + random.uniform(0, 0.5))
                continue
            if status == 401:
                return "Error: Groq rejected the API key (HTTP 401). Check GROQ_API_KEY in your .env file."
            if status == 403:
                return "Error: Groq denied access (HTTP 403). Check your account and model permissions."
            if status == 404:
                return "Error: Groq could not find the configured model (HTTP 404). Check the model ID in app.py."
            if status == 429:
                return "Error: Groq rate limit exceeded (HTTP 429) after retries. Wait, then try again."
            if status == 498:
                return "Error: Groq is at capacity (HTTP 498). Try again later."
            if status in (500, 502, 503):
                return f"Error: Groq is temporarily unavailable (HTTP {status}) after retries. Try again shortly."
            return f"Error: Groq returned HTTP {status}. Check the API request and model configuration."
        except requests.exceptions.Timeout:
            return "Error: The request to Groq timed out. Try again."
        except requests.exceptions.ConnectionError:
            return "Error: Could not connect to Groq. Check your network connection."
        except requests.exceptions.RequestException as error:
            return f"Error: Groq request failed ({type(error).__name__})."

    try:
        result = response.json()
    except ValueError:
        return "Error: Groq returned an invalid response."

    choices = result.get("choices", []) if isinstance(result, dict) else []
    if choices and isinstance(choices[0], dict):
        message = choices[0].get("message", {})
        text = message.get("content", "").strip() if isinstance(message, dict) else ""
        if text:
            try:
                quiz = json.loads(text)
            except json.JSONDecodeError:
                return "Error: Groq returned quiz content that was not valid JSON."
            return validate_quiz(quiz, num_questions)

    return "Error: Groq returned no quiz content. Please try again."


# Function to extract text from PDF
def extract_text_from_pdf(file):
    try:
        pdf_reader = PyPDF2.PdfReader(io.BytesIO(file.read()))
        return "".join([page.extract_text() for page in pdf_reader.pages])
    except Exception as e:
        return f"Error reading PDF: {str(e)}"


# Function to generate a PDF
def generate_pdf(quiz_text):
    pdf_path = os.path.join("instance", "quiz.pdf")  # Path for saving the PDF file
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)  # Ensure content fits within the page
    pdf.add_page()
    pdf.set_font("Arial", size=12)

    # Effective page width
    page_width = pdf.w - 2 * pdf.l_margin
    line_height = 10  # Space between lines
    indent_width = 10  # Indent for options

    # Process each line of input
    lines = quiz_text.split("\n")

    for line in lines:
        stripped_line = line.strip()

        if stripped_line.startswith("**Question"):  # For Questions
            pdf.set_font("Arial", style="B", size=12)  # Bold for questions
            pdf.multi_cell(page_width, line_height, stripped_line.replace("", ""), align='L')

        elif stripped_line.startswith(("a)", "b)", "c)", "d)")):  # For Options
            pdf.set_font("Arial", size=12)  # Regular font for options
            pdf.multi_cell(page_width - indent_width, line_height, stripped_line, align='L')

        elif stripped_line == "":  # Blank lines for spacing
            pdf.ln(line_height // 2)  # Add a small gap

        else:  # For general text like topic or description
            pdf.set_font("Arial", size=9)
            pdf.multi_cell(page_width, line_height, stripped_line, align='L')

    # Save the PDF
    pdf.output(pdf_path)
    return pdf_path


# Routes
@app.route("/static/<path:filename>", endpoint="static")
def static_asset(filename):
    return send_from_directory(
        os.path.join(app.root_path, "public", "static"),
        filename,
    )


@app.route("/", methods=["GET"])
def home():
    return render_template("home.html")  # Load the new homepage


@app.route("/quiz", methods=["GET"])
def index():
    return render_template("index.html")  # Redirect to the quiz page

@app.route("/result", methods=["GET", "POST"])
def result():
    if request.method == "GET":
        return render_template("result.html", has_result=False)

    quiz_id = request.form.get("quiz_id", "")
    quiz = load_quiz(quiz_id)
    if quiz is None:
        abort(404)

    questions = quiz_questions_for_attempt(quiz)
    selected_answers = {
        f"question_{index}": request.form.get(f"question_{index}", "")
        for index in range(len(questions))
    }
    if any(
        selected_answers[f"question_{index}"] not in question["options"]
        for index, question in enumerate(questions)
    ):
        return render_template(
            "take_quiz.html",
            quiz=quiz,
            quiz_id=quiz_id,
            questions=questions,
            selected_answers=selected_answers,
            error_message="Please answer every question before submitting.",
        ), 400

    results, score, recommendations = evaluate_attempt(quiz, selected_answers)
    total = len(results)

    return render_template(
        "result.html",
        has_result=True,
        topic=quiz["title"],
        total_questions=total,
        correct_answers=score,
        recommendations=recommendations,
        results=results,
        quiz_id=quiz_id,
        selected_answers=selected_answers,
    )


@app.route("/result/download", methods=["POST"])
def download_result_pdf():
    quiz_id = request.form.get("quiz_id", "")
    quiz = load_quiz(quiz_id)
    if quiz is None:
        abort(404)

    questions = quiz_questions_for_attempt(quiz)
    selected_answers = {
        f"question_{index}": request.form.get(f"question_{index}", "")
        for index in range(len(questions))
    }
    if any(
        selected_answers[f"question_{index}"] not in question["options"]
        for index, question in enumerate(questions)
    ):
        return render_template(
            "take_quiz.html",
            quiz=quiz,
            quiz_id=quiz_id,
            questions=questions,
            selected_answers=selected_answers,
            error_message="Please answer every question before downloading your report.",
        ), 400

    results, score, recommendations = evaluate_attempt(quiz, selected_answers)
    pdf_bytes = generate_performance_pdf(quiz["title"], results, score, recommendations)
    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name="quiz-performance.pdf",
    )

@app.route("/help", methods=["GET"])
def help_page():
    # Render the help page
    return render_template("help.html")


@app.route("/generate", methods=["POST"])
def generate_quiz_route():
    topic = request.form.get("topic", "").strip()
    note = request.form.get("note", "").strip()
    file = request.files.get("file")
    num_questions = request.form.get("num_questions", 5)

    try:
        num_questions = int(num_questions)
    except ValueError:
        num_questions = 5
    if not 1 <= num_questions <= 20:
        return jsonify({"error": "Choose between 1 and 20 questions."}), 400

    if topic:
        input_text = f"Generate questions on the topic: {topic}"
    elif note:
        input_text = note
    elif file and file.filename:
        input_text = extract_text_from_pdf(file)
    else:
        return jsonify({"error": "Provide text, topic, or upload a PDF."})

    generated_quiz = generate_quiz(input_text, num_questions)
    if isinstance(generated_quiz, str):
        return jsonify({"error": generated_quiz})

    quiz_id = store_quiz(generated_quiz)
    return jsonify({
        "quiz": format_quiz(generated_quiz),
        "quiz_url": url_for("take_quiz", quiz_id=quiz_id),
    })


@app.route("/quiz/<quiz_id>", methods=["GET"])
def take_quiz(quiz_id):
    quiz = load_quiz(quiz_id)
    if quiz is None:
        abort(404)

    questions = quiz_questions_for_attempt(quiz)
    return render_template(
        "take_quiz.html",
        quiz=quiz,
        quiz_id=quiz_id,
        questions=questions,
        selected_answers={},
    )


@app.route("/download", methods=["GET"])
def download_quiz():
    pdf_path = request.args.get("pdf_path")
    if pdf_path and os.path.exists(pdf_path):
        return send_file(pdf_path, as_attachment=True, attachment_filename="quiz.pdf")
    return jsonify({"error": "File not found."}), 404


if __name__ == "__main__":
    app.run(debug=True)