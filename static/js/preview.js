"use strict";
(() => {
    const preview = document.querySelector("#organization-preview");
    if (!preview) return;
    const files = [...preview.querySelectorAll(".preview-file")];
    const selectAll = preview.querySelector("#preview-select-all");
    const count = preview.querySelector("#preview-selection-count");
    const summary = preview.querySelector("#preview-folder-summary");
    const organizeButton = preview.querySelector("#organize-selected");

    function updateSelection() {
        const selected = files.filter((file) => file.checked);
        const folders = new Map();
        selected.forEach((file) => {
            const category = file.dataset.category;
            folders.set(category, (folders.get(category) || 0) + 1);
        });
        if (organizeButton) organizeButton.disabled = selected.length === 0;
        selectAll.checked = selected.length === files.length;
        selectAll.indeterminate = selected.length > 0 && selected.length < files.length;
        count.textContent = `${selected.length} of ${files.length} files selected`;
        summary.textContent = folders.size
            ? [...folders].sort(([a], [b]) => a.localeCompare(b)).map(([folder, total]) =>
                `${folder}/: ${total} ${total === 1 ? "file" : "files"}`).join("; ")
            : "No destination folders selected.";
    }

    files.forEach((file) => file.addEventListener("change", updateSelection));
    selectAll.addEventListener("change", () => {
        files.forEach((file) => { file.checked = selectAll.checked; });
        updateSelection();
    });
    selectAll.parentElement.hidden = false;
    updateSelection();
})();
