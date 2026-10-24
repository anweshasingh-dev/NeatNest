"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const script = fs.readFileSync(path.join(__dirname, "..", "static/js/preview.js"), "utf8");

function control(category) {
    const listeners = {};
    return {
        checked: true, indeterminate: false, dataset: { category },
        parentElement: { hidden: true },
        addEventListener: (type, callback) => { listeners[type] = callback; },
        change(checked) { this.checked = checked; listeners.change(); },
    };
}
function setup(categories = ["Documents", "Images", "Documents", "Miscellaneous"]) {
    const files = categories.map(control);
    const selectAll = control();
    const count = { textContent: "" };
    const summary = { textContent: "" };
    const organizeButton = { disabled: false };
    const nodes = { "#preview-select-all": selectAll, "#preview-selection-count": count, "#preview-folder-summary": summary, "#organize-selected": organizeButton };
    const preview = {
        querySelectorAll: (selector) => { assert.equal(selector, ".preview-file"); return files; },
        querySelector: (selector) => nodes[selector],
    };
    vm.runInNewContext(script, {
        document: { querySelector: (selector) => { assert.equal(selector, "#organization-preview"); return preview; } },
        fetch: () => { throw new Error("Selection must not send requests"); },
    });
    return { files, selectAll, count, summary, organizeButton };
}

test("initial selection includes all files with accurate folder totals", () => {
    const state = setup();
    assert.equal(state.count.textContent, "4 of 4 files selected");
    assert.equal(state.summary.textContent, "Documents/: 2 files; Images/: 1 file; Miscellaneous/: 1 file");
    assert.equal(state.selectAll.checked, true);
    assert.equal(state.selectAll.indeterminate, false);
    assert.equal(state.selectAll.parentElement.hidden, false);
});
test("deselecting a file updates totals and mixed select-all state", () => {
    const state = setup();
    state.files[0].change(false);
    assert.equal(state.count.textContent, "3 of 4 files selected");
    assert.equal(state.summary.textContent, "Documents/: 1 file; Images/: 1 file; Miscellaneous/: 1 file");
    assert.equal(state.selectAll.checked, false);
    assert.equal(state.selectAll.indeterminate, true);
});
test("empty categories disappear and can be selected again", () => {
    const state = setup();
    state.files[1].change(false);
    assert.equal(state.summary.textContent.includes("Images"), false);
    state.files[1].change(true);
    assert.equal(state.summary.textContent.includes("Images/: 1 file"), true);
    assert.equal(state.selectAll.checked, true);
    assert.equal(state.selectAll.indeterminate, false);
});
test("select-all clears every file and provides a clear empty summary", () => {
    const state = setup();
    state.selectAll.change(false);
    assert.equal(state.files.every((file) => !file.checked), true);
    assert.equal(state.count.textContent, "0 of 4 files selected");
    assert.equal(state.summary.textContent, "No destination folders selected.");
    assert.equal(state.selectAll.indeterminate, false);
});
test("select-all restores all files from mixed and empty selections", () => {
    const state = setup();
    state.files[2].change(false);
    state.selectAll.change(true);
    assert.equal(state.files.every((file) => file.checked), true);
    state.selectAll.change(false);
    state.selectAll.change(true);
    assert.equal(state.count.textContent, "4 of 4 files selected");
    assert.equal(state.selectAll.indeterminate, false);
});
test("individual toggles handle one file and zero selected", () => {
    const state = setup(["Miscellaneous"]);
    state.files[0].change(false);
    assert.equal(state.count.textContent, "0 of 1 files selected");
    assert.equal(state.selectAll.indeterminate, false);
    state.files[0].change(true);
    assert.equal(state.summary.textContent, "Miscellaneous/: 1 file");
    assert.equal(state.selectAll.checked, true);
});
test("select-all includes files regardless of search visibility", () => {
    const state = setup();
    state.files[0].hidden = true;
    state.selectAll.change(false);
    assert.equal(state.files[0].checked, false);
    state.selectAll.change(true);
    assert.equal(state.files[0].checked, true);
});
test("pages without a preview are left alone", () => {
    vm.runInNewContext(script, { document: { querySelector: () => null } });
});

test("organization is disabled for an empty selection and enabled again when selected", () => {
    const state = setup();
    assert.equal(state.organizeButton.disabled, false);
    state.selectAll.change(false);
    assert.equal(state.organizeButton.disabled, true);
    state.files[0].change(true);
    assert.equal(state.organizeButton.disabled, false);
});
