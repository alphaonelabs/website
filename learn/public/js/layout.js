// ── Authentication utilities ──────────────────────────────────────────
function getCookie(name) {
    try {
        const prefix = name + '=';
        const cookies = document.cookie ? document.cookie.split('; ') : [];
        for (let i = 0; i < cookies.length; i++) {
            const c = cookies[i];
            if (c.indexOf(prefix) === 0) {
                return decodeURIComponent(c.substring(prefix.length));
            }
        }
    } catch (_) {}
    return null;
}

function isTokenExpired(token) {
    try {
        const parts = String(token || '').split('.');
        let encodedPayload = null;
        if (parts.length === 2 && parts[0] && parts[1]) {
            encodedPayload = parts[0];
        } else if (parts.length === 3 && parts[0] && parts[1] && parts[2]) {
            encodedPayload = parts[1];
        } else {
            return true;
        }
        const normalized = encodedPayload.replace(/-/g, '+').replace(/_/g, '/');
        const pad = normalized.length % 4;
        const padded = pad ? normalized + '='.repeat(4 - pad) : normalized;
        const payload = JSON.parse(atob(padded));
        if (!payload || typeof payload !== 'object') return true;
        if (typeof payload.exp === 'number') {
            return (Date.now() / 1000) >= payload.exp;
        }
        return false;
    } catch (_) {
        return true;
    }
}

function getAuth() {
    const isAlphaOne = location.hostname === 'alphaonelabs.com' || location.hostname.endsWith('.alphaonelabs.com');
    const cToken = getCookie('a1_token');
    const cUserRaw = getCookie('a1_user');

    if (cToken) {
        if (isTokenExpired(cToken)) {
            logoutCookiesOnly();
            return { token: null, user: null };
        }
        if (cUserRaw) {
            try {
                const user = JSON.parse(cUserRaw);
                try {
                    localStorage.setItem('edu_token', cToken);
                    localStorage.setItem('edu_user', JSON.stringify(user));
                } catch (_) {}
                return { token: cToken, user: user };
            } catch (_) {}
        }
        try {
            if (localStorage.getItem('edu_token') === cToken) {
                const localUser = JSON.parse(localStorage.getItem('edu_user') || 'null');
                if (localUser) return { token: cToken, user: localUser };
            } else {
                localStorage.removeItem('edu_token');
                localStorage.removeItem('edu_user');
            }
        } catch (_) {}
        return { token: null, user: null };
    }

    if (isAlphaOne) {
        try {
            localStorage.removeItem('edu_token');
            localStorage.removeItem('edu_user');
        } catch (_) {}
        return { token: null, user: null };
    }

    let token = null;
    let user = null;
    try {
        token = localStorage.getItem('edu_token');
        user = JSON.parse(localStorage.getItem('edu_user') || 'null');
    } catch (_) {}

    if (token && isTokenExpired(token)) {
        try {
            localStorage.removeItem('edu_token');
            localStorage.removeItem('edu_user');
        } catch (_) {}
        return { token: null, user: null };
    }

    return {
        token: token,
        user: user
    };
}

function logoutCookiesOnly() {
    const isAlphaOne = location.hostname === 'alphaonelabs.com' || location.hostname.endsWith('.alphaonelabs.com');
    const domain = isAlphaOne ? '; domain=.alphaonelabs.com' : '';
    const secure = location.protocol === 'https:' ? '; Secure' : '';
    document.cookie = `a1_token=; path=/; max-age=0; SameSite=Lax${domain}${secure}`;
    document.cookie = `a1_user=; path=/; max-age=0; SameSite=Lax${domain}${secure}`;
    document.cookie = `a1_token=; path=/; max-age=0; SameSite=Lax${secure}`;
    document.cookie = `a1_user=; path=/; max-age=0; SameSite=Lax${secure}`;
    try {
        localStorage.removeItem('edu_token');
        localStorage.removeItem('edu_user');
        sessionStorage.clear();
    } catch (_) {}
}

function isAuthenticated() {
    const { token, user } = getAuth();
    return token && user;
}

function logout() {
    logoutCookiesOnly();
    document.dispatchEvent(new CustomEvent('a1-authchange', { detail: { user: null, token: null } }));
    window.location.href = '/login';
}

window.esc = window.esc || function (s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
};

window.cartHumanStartedAt = window.cartHumanStartedAt || Date.now();

function getGuestCartToken() {
    try {
        let token = localStorage.getItem('guest_cart_token');
        if (!token) {
            const bytes = new Uint8Array(32);
            window.crypto.getRandomValues(bytes);
            token = 'gct_' + Array.from(bytes).map((b) => b.toString(16).padStart(2, '0')).join('');
            localStorage.setItem('guest_cart_token', token);
        }
        return token;
    } catch (_) {
        return 'gct_' + String(Date.now()) + Math.random().toString(16).slice(2);
    }
}

function cartHumanProof() {
    return {
        human_started_at: window.cartHumanStartedAt,
        human_confirmed_at: Date.now(),
        company_website: '',
    };
}

function cartRequestHeaders() {
    const { token } = getAuth();
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers.Authorization = `Bearer ${token}`;
    else headers['X-Guest-Cart'] = getGuestCartToken();
    return headers;
}

window.getGuestCartToken = getGuestCartToken;
window.cartHumanProof = cartHumanProof;
window.cartRequestHeaders = cartRequestHeaders;

function runLayoutIdle(fn, delay) {
    const run = () => setTimeout(fn, delay || 900);
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', run, { once: true });
    } else {
        run();
    }
}

// ── Dark mode utilities ───────────────────────────────────────────────
window.toggleDarkMode = function () {
    const isDark = document.documentElement.classList.toggle('dark');
    localStorage.setItem('darkMode', isDark.toString());
    updateDarkModeIcon();
};

function updateDarkModeIcon() {
    const isDark = document.documentElement.classList.contains('dark');
    const icon = document.getElementById('darkModeIcon');
    const iconMobile = document.getElementById('darkModeIconMobile');
    
    if (icon) {
        icon.className = isDark ? 'fas fa-sun' : 'fas fa-moon';
        icon.title = isDark ? 'Switch to Light Mode' : 'Switch to Dark Mode';
    }
    if (iconMobile) {
        iconMobile.className = isDark ? 'fas fa-sun mr-2 text-teal-300' : 'fas fa-moon mr-2 text-teal-300';
    }
}

window.updateDarkModeIcon = updateDarkModeIcon;

function initializeDarkMode() {
    const darkModeEnabled = localStorage.getItem('darkMode') === 'true';
    if (darkModeEnabled) {
        document.documentElement.classList.add('dark');
    } else if (localStorage.getItem('darkMode') === null) {
        localStorage.setItem('darkMode', 'false');
    }
    updateDarkModeIcon();
}

// ── Layout injection ──────────────────────────────────────────────────
const _navbarPromise = fetch('/partials/navbar.html').then(res => res.text()).catch(e => { console.error('Layout fetch error:', e); return null; });
const _footerPromise = fetch('/partials/footer.html').then(res => res.text()).catch(e => { console.error('Layout fetch error:', e); return null; });

async function inject(id, textPromise, callback) {
    const el = document.getElementById(id);
    if (!el) return;
    if (el.dataset.inline === 'true') {
        if (callback && typeof callback === 'function') {
            callback();
        }
        return;
    }
    try {
        const html = await textPromise;
        if (html === null) return;
        el.innerHTML = html;
        if (typeof callback === 'function') callback();
    } catch (e) {
        console.error('Layout inject error:', e);
    }
}

// ── Profile dropdown toggle ──────────────────────────────────────────
window.toggleProfileDropdown = function () {
    const dropdown = document.getElementById('profile-dropdown');
    if (dropdown) {
        dropdown.classList.toggle('hidden');
    }
};

// ── Update auth section with profile ─────────────────────────────────
// ── Avatar helpers ───────────────────────────────────────────────────
function _getSafeAvatarUrl(url) {
    if (!url || typeof url !== 'string') return '';
    try {
        const base = (typeof window !== 'undefined' && window.location && window.location.origin)
            ? window.location.origin
            : 'https://learn.alphaonelabs.com';
        const parsed = new URL(url, base);
        if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
            return parsed.href;
        }
    } catch {
        // invalid URL
    }
    return '';
}

function _setNavAvatar(initialsId, imgId, name, username, avatarUrl) {
    const initials = (name || username || '?').split(' ').map(w => w[0]).slice(0, 2).join('').toUpperCase();
    const initialsEl = document.getElementById(initialsId);
    const imgEl      = document.getElementById(imgId);
    if (!initialsEl) return;
    const safeAvatarUrl = _getSafeAvatarUrl(avatarUrl);
    if (safeAvatarUrl) {
        initialsEl.textContent = initials;
        initialsEl.classList.add('hidden');
        if (imgEl) {
            imgEl.onerror = function () {
                this.classList.add('hidden');
                initialsEl.classList.remove('hidden');
            };
            imgEl.src = safeAvatarUrl;
            imgEl.classList.remove('hidden');
        }
    } else {
        initialsEl.textContent = initials;
        initialsEl.classList.remove('hidden');
        if (imgEl) imgEl.classList.add('hidden');
    }
}

// Keep the old profile-avatar element (button circle) in sync too
function _setNavButtonAvatar(avatarElId, name, username, avatarUrl) {
    const el = document.getElementById(avatarElId);
    if (!el) return;
    const initials = (name || username || '?').split(' ').map(w => w[0]).slice(0, 2).join('').toUpperCase();
    const safeAvatarUrl = _getSafeAvatarUrl(avatarUrl);
    if (safeAvatarUrl) {
        // Build element programmatically — avoids XSS via inline onerror with user-derived initials
        const img = document.createElement('img');
        img.src = safeAvatarUrl;
        img.className = 'w-full h-full object-cover rounded-full';
        img.alt = '';
        img.addEventListener('error', () => { el.textContent = initials; });
        el.innerHTML = '';
        el.appendChild(img);
    } else {
        el.textContent = initials;
    }
}

function updateAuthSection() {
    const { token, user } = getAuth();
    const notLoggedInDiv = document.getElementById('auth-not-logged-in');
    const loggedInDiv = document.getElementById('auth-logged-in');
    const mobileNotLoggedIn = document.getElementById('mobile-auth-not-logged-in');
    const mobileLoggedIn = document.getElementById('mobile-auth-logged-in');

    if (token && user) {
        const firstName  = user.name ? user.name.split(' ')[0] : user.username;
        const avatarUrl  = user.avatar_url || '';
        const role       = user.role || '';

        // Desktop
        if (notLoggedInDiv) notLoggedInDiv.classList.add('hidden');
        if (loggedInDiv) loggedInDiv.classList.remove('hidden');

        const notifLink = document.getElementById('notif-bell-link');
        if (notifLink) notifLink.classList.remove('hidden');
        const cartLink = document.getElementById('cart-nav-link');
        if (cartLink) cartLink.classList.remove('hidden');

        // Trigger button circle (existing id="profile-avatar")
        _setNavButtonAvatar('profile-avatar', user.name, user.username, avatarUrl);

        const greetingEl  = document.getElementById('profile-greeting');
        const usernameEl  = document.getElementById('dropdown-username');
        const roleEl      = document.getElementById('dropdown-user-role');

        if (greetingEl) greetingEl.textContent = `Hi, ${firstName}`;
        if (usernameEl) usernameEl.textContent  = `@${user.username}`;
        if (roleEl)     roleEl.textContent      = role;

        // Dropdown avatar (new elements)
        _setNavAvatar('dropdown-avatar-initials', 'dropdown-avatar-img', user.name, user.username, avatarUrl);

        // "My Public Profile" deep link
        const profileLink = document.getElementById('dropdown-view-profile-link');
        if (profileLink) profileLink.href = `/public-profile.html?username=${encodeURIComponent(user.username)}`;

        // Mobile
        if (mobileNotLoggedIn) mobileNotLoggedIn.classList.add('hidden');
        if (mobileLoggedIn)    mobileLoggedIn.classList.remove('hidden');

        _setNavAvatar('mobile-avatar-initials', 'mobile-avatar-img', user.name, user.username, avatarUrl);

        const mobileGreetingEl = document.getElementById('mobile-profile-greeting');
        const mobileRoleEl     = document.getElementById('mobile-user-role');
        if (mobileGreetingEl) mobileGreetingEl.textContent = `Hi, ${firstName}`;
        if (mobileRoleEl)     mobileRoleEl.textContent     = role;

        const mobileProfileLink = document.getElementById('mobile-view-profile-link');
        if (mobileProfileLink) mobileProfileLink.href = `/public-profile.html?username=${encodeURIComponent(user.username)}`;

        runLayoutIdle(startUnreadPolling, 1200);
        runLayoutIdle(refreshCartBadge, 1200);
    } else {
        if (notLoggedInDiv) notLoggedInDiv.classList.remove('hidden');
        if (loggedInDiv)    loggedInDiv.classList.add('hidden');
        if (mobileNotLoggedIn) mobileNotLoggedIn.classList.remove('hidden');
        if (mobileLoggedIn)    mobileLoggedIn.classList.add('hidden');

        const badge = document.getElementById('notif-unread-badge');
        if (badge) badge.classList.add('hidden');
        const notifLink = document.getElementById('notif-bell-link');
        if (notifLink) notifLink.classList.add('hidden');
        const cartBadge = document.getElementById('cart-count-badge');
        if (cartBadge) cartBadge.classList.add('hidden');
        const cartLink = document.getElementById('cart-nav-link');
        if (cartLink) cartLink.classList.add('hidden');
        stopUnreadPolling();
        runLayoutIdle(refreshCartBadge, 1200);
    }
}

window.updateAuthSection = updateAuthSection;

async function refreshUnreadBadge() {
    const badge = document.getElementById('notif-unread-badge');
    const link = document.getElementById('notif-bell-link');
    const { token } = getAuth();
        if (!badge) return;
    if (!token) {
        badge.classList.add('hidden');
        if (link) link.classList.add('hidden');
        return;
    }
    if (link) link.classList.remove('hidden');
    try {
        const res = await fetch('/api/notifications/unread-count', {
            headers: { Authorization: `Bearer ${token}` },
        });
        if (!res.ok) return;
        const body = await res.json();
        const count = (body.data && body.data.unread_count) || 0;
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : String(count);
            badge.classList.remove('hidden');
            if (link) link.classList.remove('hidden');
        } else {
            badge.classList.add('hidden');
            if (link) link.classList.remove('hidden');
        }
    } catch (_) {
        /* ignore */
    }
}

window.refreshUnreadBadge = refreshUnreadBadge;

var unreadPollTimer = null;

function startUnreadPolling() {
    if (unreadPollTimer) return;
    // Poll gently and only while the tab is visible; catch up when it becomes visible again.
    unreadPollTimer = setInterval(() => {
        if (!document.hidden) refreshUnreadBadge();
    }, 60000);
    refreshUnreadBadge();
}

document.addEventListener('visibilitychange', () => {
    if (!document.hidden && unreadPollTimer) refreshUnreadBadge();
});

function stopUnreadPolling() {
    if (!unreadPollTimer) return;
    clearInterval(unreadPollTimer);
    unreadPollTimer = null;
}

window.startUnreadPolling = startUnreadPolling;
window.stopUnreadPolling = stopUnreadPolling;

async function refreshCartBadge() {
    const badge = document.getElementById('cart-count-badge');
    const link = document.getElementById('cart-nav-link');
    const { token } = getAuth();
    if (!badge) return;
    if (!token && !localStorage.getItem('guest_cart_token')) {
        badge.classList.add('hidden');
        if (link) link.classList.add('hidden');
        return;
    }
    try {
        const res = await fetch('/api/cart', {
            headers: cartRequestHeaders(),
        });
        if (!res.ok) return;
        const body = await res.json();
        const count = (body.items || []).reduce((sum, item) => sum + Number(item.quantity || 1), 0);
        if (link) link.classList.remove('hidden');
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : String(count);
            badge.classList.remove('hidden');
        } else {
            badge.classList.add('hidden');
        }
    } catch (_) {
        /* ignore */
    }
}

window.refreshCartBadge = refreshCartBadge;

// ── Mobile menu toggle ────────────────────────────────────────────────
window.toggleMobileMenu = function () {
    const menu = document.getElementById('mobile-menu');
    if (!menu) return;
    menu.classList.toggle('hidden');
    document.body.classList.toggle('overflow-hidden');
};

// ── Accordion toggle ──────────────────────────────────────────────────
window.toggleAccordion = function (accordionId) {
    const accordion = document.getElementById(accordionId);
    const icon = document.getElementById(`${accordionId}-icon`);
    if (!accordion || !icon) return;
    accordion.classList.toggle('hidden');
    icon.classList.toggle('rotate-180', !accordion.classList.contains('hidden'));
};

// ── Click outside handlers ────────────────────────────────────────────
document.addEventListener('click', (event) => {
    const menu = document.getElementById('mobile-menu');
    const menuBtn = event.target.closest('[onclick="toggleMobileMenu()"]');
    const menuContent = event.target.closest('.mobile-menu-content');
    if (menu && !menu.classList.contains('hidden') && !menuBtn && !menuContent) {
        window.toggleMobileMenu();
    }

    // Close profile dropdown when clicking outside
    const profileBtn = document.querySelector('[onclick="toggleProfileDropdown()"]');
    const profileDropdown = document.getElementById('profile-dropdown');
    if (profileDropdown && !profileDropdown.contains(event.target) && !profileBtn?.contains(event.target)) {
        profileDropdown.classList.add('hidden');
    }
});

function applyUnreadBadgeCount(count) {
    const badge = document.getElementById('notif-unread-badge');
    if (!badge) return;
    if (count > 0) {
        badge.textContent = count > 99 ? '99+' : String(count);
        badge.classList.remove('hidden');
        badge.setAttribute('aria-label', `${count} unread notifications`);
    } else {
        badge.classList.add('hidden');
        badge.setAttribute('aria-label', '');
    }
    const link = document.getElementById('notif-bell-link');
    if (link) {
        link.setAttribute('aria-label', count > 0 ? `Notifications, ${count} unread` : 'Notifications');
    }
}

window.applyUnreadBadgeCount = applyUnreadBadgeCount;

function setActiveNavLink() {
const currentPath = window.location.pathname;
const currentKind = new URLSearchParams(window.location.search).get('kind');

const links = document.querySelectorAll('.nav-link[href]');

links.forEach((link) => {
    const target = new URL(link.href);
    const targetPath = target.pathname;
    const targetKind = target.searchParams.get('kind');

    let isActive = targetPath === currentPath;

    // Learn and Teach share the same pathname
    if (isActive && targetKind !== null) {
        isActive = targetKind === currentKind;
    }

    if (isActive) {
        link.setAttribute('aria-current', 'page');
    } else {
        link.removeAttribute('aria-current');
    }
});

}

// ── Initialize on DOM ready ───────────────────────────────────────────
let layoutInitPromise = null;

async function initLayout() {
    if (!layoutInitPromise) {
        layoutInitPromise = (async () => {
            initializeDarkMode();
            await Promise.all([
                inject('site-navbar', _navbarPromise, updateAuthSection),
                inject('site-footer', _footerPromise),
            ]);
            updateDarkModeIcon();
            setActiveNavLink();
        })();
    }
    return layoutInitPromise;
}

window.initLayout = initLayout;

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initLayout);
} else {
    initLayout();
}

// Conditional rendering for the "Join Lobby Classroom" button.
// These elements only exist on the homepage, so we guard against nulls.
document.addEventListener('DOMContentLoaded', () => {
    const loggedInEl = document.getElementById('join-logged-in');
    const notLoggedInEl = document.getElementById('join-not-logged-in');
    if (!loggedInEl || !notLoggedInEl) return;

    const authed = isAuthenticated();
    loggedInEl.style.display = authed ? 'flex' : 'none';
    notLoggedInEl.style.display = authed ? 'none' : 'flex';
});
