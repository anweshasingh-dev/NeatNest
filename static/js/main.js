"use strict";
(() => {
    const body = document.body;
    const $ = (selector) => document.querySelector(selector);
    const $$ = (selector) => [...document.querySelectorAll(selector)];
    let preferences = { name: "User" };
    try {
        const saved = JSON.parse(localStorage.getItem("neatnest-preferences") || "{}");
        if (typeof saved.name === "string") preferences.name = saved.name.trim().slice(0, 32) || "User";
    } catch { /* Storage can be unavailable in private browser sessions. */ }

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const heroAnimation = $("#hero-animation");
    function syncIllustrationAnimation() {
        const svg = heroAnimation?.contentDocument?.documentElement;
        if (!svg || typeof svg.pauseAnimations !== "function") return;
        if (reducedMotion.matches) svg.pauseAnimations();
        else svg.unpauseAnimations();
    }
    function applyPreferences() {
        $$("[data-user-name]").forEach((node) => { node.textContent = preferences.name; });
        const paused = reducedMotion.matches;
        body.classList.toggle("pause-animation", paused);
        syncIllustrationAnimation();
    }
    heroAnimation?.addEventListener("load", syncIllustrationAnimation);
    reducedMotion.addEventListener("change", applyPreferences);
    function persistPreferences() {
        try { localStorage.setItem("neatnest-preferences", JSON.stringify(preferences)); return true; }
        catch { return false; }
    }
    let toastTimer;
    function toast(message) {
        clearTimeout(toastTimer);
        const node = $("#toast");
        node.textContent = message;
        node.hidden = false;
        toastTimer = setTimeout(() => { node.hidden = true; }, 4500);
    }
    applyPreferences();

    function updateClock() {
        const now = new Date();
        const hours = now.getHours();
        $(".hour-hand").style.transform = "rotate(" + ((hours % 12) * 30 + now.getMinutes() / 2) + "deg)";
        $(".minute-hand").style.transform = "rotate(" + (now.getMinutes() * 6 + now.getSeconds() / 10) + "deg)";
        $(".second-hand").style.transform = "rotate(" + (now.getSeconds() * 6) + "deg)";
        $(".clock").setAttribute("aria-label", "Your local time: " + now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
        $("#greeting").textContent = hours < 12 ? "Good morning," : hours < 17 ? "Good afternoon," : "Good evening,";
    }
    updateClock();
    setInterval(updateClock, 1000);
    if (body.dataset.scanned === "true") {
        $("#last-scan").textContent = "Last scan · " + new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    }

    function openOrganizer() {
        $("#organize").scrollIntoView({ block: "start" });
        $("#folder-path").focus({ preventScroll: true });
    }
    $$("[data-organize]").forEach((link) => {
        link.addEventListener("click", (event) => {
            event.preventDefault();
            history.replaceState(null, "", "#organize");
            openOrganizer();
        });
    });

    const rows = $$("[data-file-row]");
    $("#file-search").addEventListener("input", (event) => {
        const query = event.target.value.trim().toLocaleLowerCase();
        let visible = 0;
        rows.forEach((row) => {
            const matches = row.textContent.toLocaleLowerCase().includes(query);
            row.hidden = !matches;
            if (matches) visible += 1;
        });
        const status = $("#search-status");
        if (!rows.length) status.textContent = query ? "Scan a folder first to search your files." : "";
        else status.textContent = query ? (visible ? visible + " of " + rows.length + " files match your search." : "No files match your search. Try another name or extension.") : "";
        if (query) {
            $("#results").scrollIntoView({ block: "start" });
        }
    });
    document.addEventListener("keydown", (event) => {
        const editing = event.target.closest("input, textarea, select, [contenteditable='true']");
        if (event.key === "/" && !editing && !event.ctrlKey && !event.metaKey && !event.altKey && !$("#settings-dialog").open) {
            event.preventDefault();
            $("#file-search").focus();
        }
    });

    const dialog = $("#settings-dialog");
    let settingsTrigger = null;
    $$("[data-settings]").forEach((button) => {
        button.addEventListener("click", () => {
            settingsTrigger = button;
            $("#display-name").value = preferences.name === "User" ? "" : preferences.name;
            dialog.showModal();
        });
    });
    $("#close-settings").addEventListener("click", () => { dialog.close(); });
    dialog.addEventListener("click", (event) => { if (event.target === dialog && (event.clientX < dialog.getBoundingClientRect().left || event.clientX > dialog.getBoundingClientRect().right || event.clientY < dialog.getBoundingClientRect().top || event.clientY > dialog.getBoundingClientRect().bottom)) dialog.close(); });
    dialog.addEventListener("close", () => { settingsTrigger?.focus(); });
    $("#preferences-form").addEventListener("submit", (event) => {
        event.preventDefault();
        preferences.name = $("#display-name").value.trim().slice(0, 32) || "User";
        applyPreferences();
        const saved = persistPreferences();
        dialog.close();
        toast(saved ? "All set. Make yourself at home." : "Preferences applied for this visit. Browser storage is unavailable.");
    });
    $$("form[method='post']").forEach((form) => {
        form.addEventListener("submit", () => {
            const button = form.querySelector("button[type='submit']");
            if (button.dataset.submitting) return;
            button.dataset.submitting = "true";
            button.setAttribute("aria-disabled", "true");
            button.setAttribute("aria-busy", "true");
            button.querySelector("span").textContent = button.dataset.loadingLabel;
            // Keep the successful submit button enabled so its action value reaches Flask.
            button.addEventListener("click", (event) => { event.preventDefault(); });
        });
    });
})();
