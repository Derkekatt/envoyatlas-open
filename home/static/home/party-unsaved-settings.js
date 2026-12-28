// The organiser's settings form in the lobby is separate from «Start parti nå».
// A change typed into the settings but never saved used to be lost without a
// word when the game was started (23 November: a round time of one hour stayed
// at one hour). Now the page says that the change is not saved yet, the start
// waits until it is, and leaving the page asks first.
(() => {
    const form = document.querySelector('form[data-party-settings-form]');
    if (!form) return;
    const notice = form.querySelector('[data-settings-unsaved]');
    const startForm = document.getElementById('party-start-form');
    const startNotice = document.querySelector('[data-start-unsaved]');
    let saving = false;
    // Compare with the values the page was rendered with (also after the
    // browser restores typed values on back/forward navigation).
    const changed = element => {
        if (!element.name || element.disabled || ['hidden', 'submit', 'button', 'reset'].includes(element.type)) return false;
        if (element.type === 'checkbox' || element.type === 'radio') return element.checked !== element.defaultChecked;
        if (element.tagName === 'SELECT') {
            const options = [...element.options];
            return options.some(option => option.defaultSelected)
                ? options.some(option => option.selected !== option.defaultSelected)
                : element.selectedIndex > 0;
        }
        return element.value !== element.defaultValue;
    };
    // A form the server sent back with errors is shown with the rejected
    // values: they are not saved either.
    const rejected = form.hasAttribute('data-settings-rejected');
    const unsaved = () => rejected || [...form.elements].some(changed);
    const refresh = () => {
        const dirty = unsaved();
        if (notice) notice.hidden = !dirty;
        if (startNotice && !dirty) startNotice.hidden = true;
        form.toggleAttribute('data-unsaved', dirty);
        return dirty;
    };
    form.addEventListener('input', refresh);
    form.addEventListener('change', refresh);
    form.addEventListener('submit', () => { saving = true; });
    startForm?.addEventListener('submit', event => {
        if (!refresh()) return;
        event.preventDefault();
        if (startNotice) startNotice.hidden = false;
        const details = form.closest('details');
        if (details) details.open = true;
    });
    window.addEventListener('beforeunload', event => {
        if (saving || !unsaved()) return;
        event.preventDefault();
        event.returnValue = '';
    });
    refresh();
})();
