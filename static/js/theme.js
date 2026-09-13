/**
 * Theme manager — Light / Dark / System.
 *
 * LOADED IN <head> (before the page renders) as an Anti-FOUC measure,
 * so the correct theme is applied before any visible content is painted.
 *
 * Theme resolution priority:
 *   1. Saved user preference  (localStorage key: "theme")
 *   2. System preference      (prefers-color-scheme media query)
 *   3. Default                (light)
 *
 * All theme logic lives here — keep main.js free of theme code.
 */
(function () {
    "use strict";

    var STORAGE_KEY = "theme";
    var THEMES = ["light", "dark", "system"];

    function getSystemTheme() {
        if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
            return "dark";
        }
        return "light";
    }

    function getSaved() {
        var saved = localStorage.getItem(STORAGE_KEY);
        return THEMES.indexOf(saved) !== -1 ? saved : null;
    }

    /**
     * Apply a theme to <html data-bs-theme="...">.
     * "system" resolves to the system preference at the moment of applying.
     */
    function apply(theme) {
        var resolved = theme === "system" ? getSystemTheme() : theme;
        document.documentElement.setAttribute("data-bs-theme", resolved);
    }

    // --- Anti-FOUC: apply immediately, before the body is parsed ----------
    apply(getSaved() || "system");

    // Re-apply when the system preference changes while user is on "system".
    if (window.matchMedia) {
        window.matchMedia("(prefers-color-scheme: dark)").addEventListener(
            "change",
            function () {
                if (getSaved() === null) {
                    apply("system");
                }
            }
        );
    }

    // --- Minimal public API used by main.js (theme toggle) ----------------
    window.ThemeManager = {
        getTheme: function () {
            return getSaved() || "system";
        },

        setTheme: function (theme) {
            if (THEMES.indexOf(theme) === -1) {
                return;
            }
            localStorage.setItem(STORAGE_KEY, theme);
            apply(theme);
        },

        nextTheme: function () {
            var current = this.getTheme();
            var next = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
            this.setTheme(next);
            return next;
        },
    };
})();