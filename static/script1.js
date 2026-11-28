$(document).ready(function () {
    // Handle form submission
    $('#quiz-form').submit(function (e) {
        e.preventDefault();
        let formData = new FormData(this);
        $('#quiz-link-section').hide();
        $('#quiz-link-message').text('');

        $.ajax({
            url: '/generate',
            type: 'POST',
            data: formData,
            contentType: false,
            processData: false,
            success: function (response) {
                if (response.error) {
                    $('#error-message').text(response.error).show();
                    $('#quiz-section').hide();
                    return;
                }

                if (response.quiz && response.quiz.startsWith("Error:")) {
                    $('#error-message').text(response.quiz).show();
                    $('#quiz-section').hide();
                    return;
                }

                $('#error-message').hide();
                $('#quiz-list').empty();

                let questions = response.quiz.split('\n').map(line => line.trim()).filter(Boolean);
                questions.forEach((rawLine) => {
                    const line = rawLine.replace(/\*\*/g, '');
                    const item = $('<li>');

                    if (/^Question\s+\d+\s*:/i.test(line)) {
                        item.addClass('question').append($('<strong>').text(line));
                    } else if (/^[a-d]\)/i.test(line)) {
                        item.addClass('option').css('margin-left', '20px').text(line);
                    } else if (/^Answer\s*:/i.test(line)) {
                        item.addClass('answer').append($('<strong>').text(line));
                    } else {
                        item.text(line);
                    }

                    $('#quiz-list').append(item);
                });

                const quizUrl = new URL(response.quiz_url, window.location.href).href;
                $('#attempt-quiz').attr('href', quizUrl);
                $('#quiz-url').val(quizUrl);
                $('#quiz-link-section').show();
                $('#quiz-section').show();
            },
            error: function () {
                $('#error-message').text('An error occurred while generating the quiz.').show();
                $('#quiz-section').hide();
            }
        });
    });

    $('#copy-quiz-link').click(async function () {
        const input = $('#quiz-url')[0];
        try {
            await navigator.clipboard.writeText(input.value);
            $('#quiz-link-message').text('Quiz link copied.');
        } catch {
            input.focus();
            input.select();
            $('#quiz-link-message').text('Clipboard access is unavailable. The link is selected; copy it with Ctrl+C.');
        }
    });

    // Handle PDF download
    $('#download-quiz').click(function () {
        const { jsPDF } = window.jspdf;
        const doc = new jsPDF();

        doc.setFont("helvetica", "bold");
        doc.setFontSize(12);
        doc.text("Generated Quiz", 10, 10);

        const margin = 12;
        const pageWidth = doc.internal.pageSize.getWidth();
        const pageHeight = doc.internal.pageSize.getHeight();
        const bottomMargin = 15;
        const lineHeight = 6;
        let y = 20;

        $('#quiz-list').find('li').each((_, q) => {
            const item = $(q);
            const text = item.text().trim();
            if (!text) return;

            const isOption = item.hasClass('option');
            const x = isOption ? margin + 8 : margin;
            const width = pageWidth - x - margin;

            doc.setFont("helvetica", item.hasClass('question') || item.hasClass('answer') ? "bold" : "normal");
            doc.setFontSize(item.hasClass('question') ? 12 : 10);

            const lines = doc.splitTextToSize(text, width);
            const itemHeight = lines.length * lineHeight;
            if (y + itemHeight > pageHeight - bottomMargin && y > margin) {
                doc.addPage();
                y = margin;
            }

            lines.forEach((line) => {
                if (y + lineHeight > pageHeight - bottomMargin) {
                    doc.addPage();
                    y = margin;
                }
                doc.text(line, x, y);
                y += lineHeight;
            });
            y += 2;
        });

        doc.save("quiz.pdf");
    });
});
