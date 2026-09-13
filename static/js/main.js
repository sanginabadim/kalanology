/**
 * General application JavaScript.
 *
 * Theme logic intentionally lives in static/js/theme.js — do not move it here.
 */
(function () {
    "use strict";

    var THEME_LABELS = {
        light: "تم روشن",
        dark: "تم تیره",
        system: "تم سیستم",
    };

    function updateToggleUI(toggle, theme) {
        var label = THEME_LABELS[theme] || theme;
        toggle.setAttribute("title", "تم فعلی: " + label);
        toggle.setAttribute("aria-label", "تغییر تم نمایش — فعلی: " + label);
    }

    document.addEventListener("DOMContentLoaded", function () {
        var toggle = document.getElementById("theme-toggle");

        if (toggle && window.ThemeManager) {
            updateToggleUI(toggle, window.ThemeManager.getTheme());

            toggle.addEventListener("click", function () {
                var next = window.ThemeManager.nextTheme();
                updateToggleUI(toggle, next);
            });
        }
    });
})();