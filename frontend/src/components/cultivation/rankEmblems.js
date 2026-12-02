// Rank emblems: game-icons.net shapes (CC BY 3.0, see assets/ranks/CREDITS.md),
// one per step of the default ladder; a longer custom ladder reuses the last one.
const ICONS = import.meta.glob('../../assets/ranks/*.svg', { eager: true, query: '?url', import: 'default' });
const ICON_URLS = Object.keys(ICONS)
  .sort()
  .map((path) => ICONS[path]);

/** The emblem a rank uses: its own, the last one past the end of the list. */
export const emblemIndex = (index) => Math.min(Math.max(Number(index) || 0, 0), ICON_URLS.length - 1);

/** The shape of a rank's emblem, for a mask drawn in any colour. */
export const rankEmblemUrl = (index) => ICON_URLS[emblemIndex(index)];
