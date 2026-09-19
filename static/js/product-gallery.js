/**
 * Product gallery — thumbnail switching + full-size preview.
 *
 * Scoped to the [data-product-gallery] container, so pages without a gallery
 * do nothing at all. The zoom Modal itself is driven by Bootstrap's own
 * data-bs-* attributes; this file only keeps the shown image in sync.
 */
(function () {
    "use strict";

    document.addEventListener("DOMContentLoaded", function () {
        var gallery = document.querySelector("[data-product-gallery]");
        if (!gallery) { return; }

        var mainImage = gallery.querySelector("[data-gallery-main]");
        var thumbs = gallery.querySelectorAll("[data-gallery-thumb]");
        if (!mainImage || !thumbs.length) { return; }

        var modalImage = document.getElementById("product-gallery-modal-image");

        function selectThumb(thumb) {
            var image = thumb.querySelector("img");
            if (!image) { return; }

            mainImage.src = image.getAttribute("src");
            mainImage.alt = image.getAttribute("alt") || mainImage.alt;

            // The zoom Modal always shows whatever the gallery currently shows.
            if (modalImage) {
                modalImage.src = mainImage.src;
                modalImage.alt = mainImage.alt;
            }

            var index;
            for (index = 0; index < thumbs.length; index += 1) {
                thumbs[index].setAttribute(
                    "aria-current",
                    thumbs[index] === thumb ? "true" : "false"
                );
            }
        }

        // Event delegation: a single listener for every (current and future) tile.
        gallery.addEventListener("click", function (event) {
            var thumb = event.target.closest("[data-gallery-thumb]");

            if (thumb && gallery.contains(thumb)) {
                selectThumb(thumb);
            }
        });
    });
})();