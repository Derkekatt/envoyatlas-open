(() => {
    document.querySelectorAll('input[data-party-password]').forEach(input => {
        // Values are always freshly typed; hashes are never sent to the browser.
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'button button-secondary';
        toggle.textContent = gettext("Vis passord");
        toggle.setAttribute('aria-pressed', 'false');
        if (input.id) toggle.setAttribute('aria-controls', input.id);
        toggle.addEventListener('click', () => {
            const show = input.type === 'password';
            input.type = show ? 'text' : 'password';
            toggle.textContent = show ? gettext("Skjul passord") : gettext("Vis passord");
            toggle.setAttribute('aria-pressed', String(show));
        });
        input.after(toggle);
    });
})();
