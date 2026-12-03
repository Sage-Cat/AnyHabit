// A running timer may ask every so many minutes whether the user still works.
// Shared by the timer card and the prompt shown on every page.

export const TIMERS_CHANGED = 'timers-changed';

/** Tell the other timer views to reload; ``origin`` lets a view skip its own news. */
export const announceTimers = (origin) => window.dispatchEvent(new CustomEvent(TIMERS_CHANGED, { detail: { origin } }));

export const CHECK_CHOICES = [10, 15, 20, 30, 45, 60];

/** Ask for desktop notifications once; call it from a click so the browser shows its prompt. */
export function askToNotify() {
  if (typeof Notification === 'undefined' || Notification.permission !== 'default') return;
  Notification.requestPermission()?.catch?.(() => {});
}

/** A desktop notification when the user allowed them, else ``null``. */
export function desktopNotice(title, options) {
  if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return null;
  try {
    return new Notification(title, options);
  } catch {
    return null;
  }
}
