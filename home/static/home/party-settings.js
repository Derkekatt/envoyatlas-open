(() => {
    for (const form of document.querySelectorAll('form')) {
        if (!form.querySelector('[name="start_units_mode"]')) continue;
        const showField = (name, show) => {
            const input = form.querySelector(`[name="${name}"]`);
            const row = input?.closest('.party-form-row');
            if (row) row.hidden = !show;
        };
        // The start ways are check boxes (16 December 2026): the rules for
        // empty places only matter when the party starts at the deadline.
        const checked = (name, value) => Boolean(form.querySelector(`[name="${name}"][value="${value}"]`)?.checked);
        const update = () => {
            const mode = form.querySelector('[name="start_units_mode"]')?.value;
            const atDeadline = checked('start_triggers', 'at');
            // The computer takes the empty places, so none are waited for or made neutral.
            const computer = Boolean(form.querySelector('[name="computer_players"]')?.checked);
            showField('computer_level', computer);
            showField('minimum_players', atDeadline);
            showField('unfilled_action', atDeadline && !computer);
            const neutralize = atDeadline && !computer && form.querySelector('[name="unfilled_action"]')?.value === 'neutralize';
            showField('confirm_neutralize', neutralize);
            const impact = form.querySelector('[data-neutralization-impact]');
            if (impact) impact.hidden = !neutralize;
            showField('start_units_duration', mode === 'players');
            showField('inactivity_rounds', !!form.querySelector('[name="inactivity_enabled"]')?.checked);
            // Only a game master can decide the battles.
            const master = !!form.querySelector('[name="game_master"]')?.checked;
            const battles = form.querySelector('[name="battles"]');
            if (battles && !master) battles.checked = false;
            showField('battles', master);
            showField('commitment_minimum', !!form.querySelector('[name="commitment_minimum_enabled"]')?.checked);
            // Without chat there is nothing to show anonymously.
            showField('anonymous_chat', !checked('chat_press', 'none'));
            const password = form.querySelector('[name="party_password"]');
            const usesPassword = form.querySelector('[name="access"]')?.value === 'password';
            showField('party_password', usesPassword);
            if (password) password.disabled = !usesPassword;
        };
        form.addEventListener('invalid', event => {
            let container = event.target.closest('details');
            while (container) {
                container.open = true;
                container = container.parentElement?.closest('details');
            }
        }, true);
        form.addEventListener('change', update);
        update();
    }
})();
