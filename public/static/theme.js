(() => {
    const storageKey = "quiz-generator-theme";
    const selector = document.querySelector("[data-theme-select]");
    const savedTheme = window.localStorage.getItem(storageKey);
    const initialTheme = savedTheme === "dark" ? "dark" : "light";

    document.documentElement.dataset.theme = initialTheme;

    if (!selector) {
        return;
    }

    selector.value = initialTheme;
    selector.addEventListener("change", () => {
        const selectedTheme = selector.value === "dark" ? "dark" : "light";
        document.documentElement.dataset.theme = selectedTheme;
        window.localStorage.setItem(storageKey, selectedTheme);
    });
})();
