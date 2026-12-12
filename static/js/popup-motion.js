export function setupPopupDismissal(popup, hide) {
    let revision = 0;

    function reset() {
        revision++;
        popup.classList.remove("motion-dismiss");
        popup.inert = false;
    }

    function dismiss() {
        if (popup.classList.contains("motion-dismiss")) return;
        const current = ++revision;
        popup.classList.add("motion-dismiss");
        popup.inert = true;

        const finish = () => {
            if (current !== revision) return;
            hide();
            reset();
        };
        const animation = popup.getAnimations?.().find((item) => item.animationName === "priamui-dismiss");
        if (animation) animation.finished.then(finish, finish);
        else finish();
    }

    return { dismiss, reset };
}
