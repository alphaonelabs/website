(() => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'a1-btn a1-back-to-top';
    button.setAttribute('aria-label', 'Back to top');
    button.innerHTML = '<svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5m-7 7 7-7 7 7"/></svg>';

    const updateVisibility = () => {
        const hidden = window.scrollY < 300;
        if (button.hidden !== hidden) button.hidden = hidden;
    };

    button.addEventListener('click', () => {
        document.querySelector('header a[href="/"]')?.focus({ preventScroll: true });
        window.scrollTo({
            top: 0,
            behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
        });
    });

    updateVisibility();
    document.querySelector('main').after(button);
    window.addEventListener('scroll', updateVisibility, { passive: true });
    window.addEventListener('pageshow', updateVisibility);
})();
