/* The native POST also works without JavaScript. Existing beforeunload and
   setup autosave handlers protect edits when the selected page reloads. */
(() => {
    document.querySelectorAll('.language-selector select').forEach(select => {
        select.addEventListener('change', () => select.form.requestSubmit());
    });
})();
