/* YouTube makes no requests until the visitor explicitly loads its player. */
(() => {
    "use strict";
    const form = document.getElementById("help-video-form");
    if (form) {
        const source = form.querySelector("#id_source");
        const url = form.querySelector("#id_external_url");
        const upload = form.querySelector("#id_upload");
        const urlField = form.querySelector("[data-video-url-field]");
        const uploadField = form.querySelector("[data-video-upload-field]");
        const preview = form.querySelector("[data-video-preview]");
        if (source && url && upload && urlField && uploadField && preview) {
            const showSource = () => {
                const uploading = source.value === "upload";
                uploadField.hidden = !uploading;
                urlField.hidden = uploading;
                // Retain both selections when switching back, but submit only
                // the active source. Hidden inputs alone would still submit.
                url.disabled = uploading;
                upload.disabled = !uploading;
                preview.hidden = source.value !== "youtube";
            };
            source.addEventListener("change", showSource);
            showSource();
        }
    }
    document.querySelectorAll("[data-youtube-player]").forEach((player) => {
        const button = player.querySelector("[data-youtube-play]");
        const stage = player.querySelector("[data-youtube-stage]");
        const notice = player.querySelector("[data-youtube-notice]");
        const id = player.dataset.youtubeId || "";
        if (!button || !stage || !notice || !/^[A-Za-z0-9_-]{11}$/.test(id)) return;
        button.addEventListener("click", () => {
            if (stage.querySelector("iframe")) return;
            const frame = document.createElement("iframe");
            // The host and path are ours, never an administrator's raw URL.
            frame.src = "https://www.youtube-nocookie.com/embed/" + id + "?rel=0";
            frame.title = player.dataset.playerTitle || "YouTube";
            frame.referrerPolicy = "strict-origin-when-cross-origin";
            frame.allow = "encrypted-media; picture-in-picture; fullscreen";
            frame.allowFullscreen = true;
            frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-presentation");
            stage.replaceChildren(frame);
            notice.textContent = gettext("YouTube-spilleren er lastet inn. Start videoen i spilleren.");
            frame.focus();
        });
    });
})();
