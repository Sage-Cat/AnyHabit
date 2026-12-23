import { chromium } from 'playwright';

// Browser test for the cultivation UI (/practice, /practice/:habitId).
// Re-runnable: every run creates its own uniquely named habit.
const BASE = process.env.ANYHABIT_URL || 'http://127.0.0.1:5173';
const failures = [];
const consoleErrors = [];

function check(label, ok, detail = '') {
  if (ok) console.log(`  PASS  ${label}`);
  else {
    failures.push(`${label} ${detail}`.trim());
    console.log(`  FAIL  ${label} ${detail}`);
  }
}

const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {});
const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
const page = await context.newPage();

page.on('console', (msg) => {
  // Failed resource loads from deliberate 4xx probes are not app errors.
  if (msg.type() === 'error' && !/status of 40[0-9]/.test(msg.text())) consoleErrors.push(msg.text());
});
page.on('pageerror', (err) => consoleErrors.push(`PAGEERROR: ${err.message}`));

const habitName = `Режим сну ${Date.now()}`;
let habitId = null;

try {
  console.log('\n[1] Sign in');
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.getByPlaceholder("Email або ім'я користувача").fill('owner@anyhabit.local');
  await page.getByPlaceholder('••••••••').fill('e2e-password');
  await page.locator('form button[type="submit"]').click();
  await page.waitForSelector('text=Головна', { timeout: 10000 });
  check('signed in', true);

  console.log('\n[2] Navigate to the page and create a sleep habit');
  await page.getByRole('button', { name: 'Культивація' }).first().click();
  await page.waitForURL('**/practice');
  await page.waitForSelector('h1:has-text("Культивація")');
  check('sidebar link opens /practice', true);
  check('rank card renders', (await page.locator('[data-testid="rank-name"]').innerText()).trim().length > 0);

  await page.locator('#new-practice-habit').click();
  await page.waitForSelector('#new-habit-form');
  await page.getByLabel('Етап', { exact: true }).selectOption('planned');
  check('a planned habit asks for its start date', (await page.getByLabel('Дата початку').count()) === 1);
  await page.getByLabel('Етап', { exact: true }).selectOption('formation');
  await page.getByLabel('Назва', { exact: true }).fill(habitName);
  await page.getByLabel('Підйом не пізніше').fill('23:59');
  check(
    'sleep level fields offer a bedtime limit',
    (await page.getByLabel('Заснути до', { exact: true }).count()) === 1
  );
  await page.getByLabel('Сон від, год').fill('7');
  await page.getByLabel('Сон до, год').fill('9');
  await page.getByRole('button', { name: 'Створити', exact: true }).click();
  await page.waitForSelector('text=Звичку додано до культивації', { timeout: 10000 });
  const row = page.locator('[data-testid="habit-pagoda"] [data-testid="pagoda-habit"]', { hasText: habitName });
  await row.waitFor({ timeout: 10000 });
  check('new habit shows up in the pagoda', true);
  const place = await row.evaluate((element) => ({
    floor: element.closest('[data-testid="pagoda-floor"]')?.dataset.floor,
    chamber: element.closest('[data-testid="pagoda-chamber"]')?.dataset.stage,
    percent: element.querySelector('[data-testid="pagoda-percent"]')?.textContent
  }));
  check(
    'a new habit sits on the first floor, in the formation tier',
    place.floor === '1' && place.chamber === 'formation',
    JSON.stringify(place)
  );
  check('its token shows the readiness in percent', /^\d{1,2}%$/.test(place.percent || ''), place.percent);
  const floorOrder = await page
    .locator('[data-testid="pagoda-floor"]')
    .evaluateAll((items) => items.map((item) => item.dataset.floor).join(','));
  check('the pagoda has five floors, the fifth on top', floorOrder === '5,4,3,2,1', floorOrder);
  const topPlaque = await page.locator('[data-testid="pagoda-floor"][data-floor="5"] .pg-plaque').innerText();
  check('with no habit above level 5 the top floor is just «Рівень 5»', topPlaque.trim() === 'Рівень 5', topPlaque);
  check(
    'the active habit cards are gone',
    (await page.locator('[data-testid="habit-card"]').count()) === 0 &&
      (await page.locator('[data-testid="active-habits"]').count()) === 0
  );
  check(
    'the progress section, its charts and the readiness list are gone',
    (await page
      .locator(
        '[data-testid="cultivation-progress"], [data-testid="breakthrough-history"], [data-testid="readiness-now"], [aria-label="Період"]'
      )
      .count()) === 0 && !(await page.locator('main, body').first().innerText()).includes('Прогрес культивації')
  );
  const practiceRank = page.locator('[data-testid="rank-card"]');
  const percent = practiceRank.locator('[data-testid="breakthrough-percent"]');
  await percent.waitFor({ timeout: 10000 });
  check(
    'rank card shows Прорив in percent',
    /^\d{1,2}%$/.test((await percent.innerText()).trim()),
    await percent.innerText()
  );
  const formationCount = await practiceRank.locator('[data-testid="stage-count-formation"]').innerText();
  check('rank card counts habits per stage', Number(formationCount.match(/\d+/)?.[0]) >= 1, formationCount);
  await practiceRank.locator('[data-testid="stage-timeline"] .recharts-surface').hover();
  const stageTip = practiceRank.locator('[data-testid="stage-timeline"] .recharts-tooltip-item-name');
  await stageTip.first().waitFor({ timeout: 5000 });
  const tipOrder = await stageTip.allInnerTexts();
  check(
    'stage tooltip lists stages as they stack',
    tipOrder.join('|') === 'Інтегровані|Стабілізація|Формування|Заплановані',
    tipOrder.join('|')
  );

  await row.getByRole('link', { name: habitName }).click();
  await page.waitForURL(/\/practice\/\d+$/);
  habitId = page.url().match(/\/practice\/(\d+)$/)[1];
  const todayBlock = page.locator('[data-testid="today-block"]');
  await todayBlock.waitFor({ timeout: 10000 });
  check('readiness row opens the habit page', true);
  check('habit page shows the requirement', (await todayBlock.innerText()).includes('23:59'));
  check(
    'no data yet is reported as such',
    (await todayBlock.locator('[data-testid="today-status"]').innerText()).trim() === 'Немає даних'
  );

  console.log('\n[3] Sleep entry from the habit page');
  await todayBlock.getByRole('button', { name: 'Внести сон' }).click();
  await page.waitForSelector('#sleep-entry-form');
  const defaultBed = await page.getByLabel('Час засинання').inputValue();
  check('bedtime is prefilled with 23:00 of the previous day', defaultBed.endsWith('T23:00'), defaultBed);
  const wakeValue = await page.getByLabel('Час пробудження').inputValue();
  check('wake time is prefilled on a 5-minute grid', Number(wakeValue.slice(-2)) % 5 === 0, wakeValue);

  // The backend reads these values in the user's configured timezone, so
  // "now" is computed in that zone; 8 hours of sleep ending now is deterministic.
  const { bedValue, wakeValueNow } = await page.evaluate(async () => {
    const overview = await (await fetch('/cultivation/overview', { credentials: 'include' })).json();
    const parts = Object.fromEntries(
      new Intl.DateTimeFormat('en-GB', {
        timeZone: overview.timezone,
        hourCycle: 'h23',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit'
      })
        .formatToParts(new Date())
        .map((p) => [p.type, p.value])
    );
    const wake = new Date(
      Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, Math.floor(+parts.minute / 5) * 5)
    );
    const bed = new Date(wake.getTime() - 8 * 3600 * 1000);
    const fmt = (d) => d.toISOString().slice(0, 16);
    return { bedValue: fmt(bed), wakeValueNow: fmt(wake) };
  });
  await page.getByLabel('Час засинання').fill(bedValue);
  await page.getByLabel('Час пробудження').fill(wakeValueNow);
  await page.getByRole('button', { name: 'Записати сон' }).click();
  const toast = page.locator('text=/Сон записано/').first();
  await toast.waitFor({ timeout: 10000 });
  const toastText = (await toast.innerText()).trim();
  check('toast reports the resulting day status', /Сон записано.*:\s*\S+/.test(toastText), toastText);
  const statusLabel = toastText.split(':').pop().trim();
  check('good night counts as success', statusLabel === 'Успіх', statusLabel);
  await page.waitForFunction(
    () =>
      document.querySelector('[data-testid="today-block"] [data-testid="today-status"]')?.textContent.trim() !==
      'Немає даних',
    null,
    { timeout: 10000 }
  );

  console.log('\n[4] Habit page');
  check('habit page shows the title', (await page.locator('[data-testid="habit-title"]').innerText()) === habitName);
  const detailPill = (
    await page.locator('[data-testid="today-block"] [data-testid="today-status"]').innerText()
  ).trim();
  check('day status appears on the habit page', detailPill === statusLabel, detailPill);
  const dayCells = await page.locator('[data-testid="day-calendar"] button').count();
  check('calendar renders day cells', dayCells >= 1, String(dayCells));
  const todayCell = await page.locator('[data-testid="day-calendar"] button').last().getAttribute('aria-label');
  check('calendar marks today with the status', todayCell.endsWith(statusLabel), todayCell);
  const todayCellTip = await page.locator('[data-testid="day-calendar"] button').last().getAttribute('title');
  check("the calendar's tooltip names a success by icon", todayCellTip.endsWith('— ✅'), todayCellTip);
  check('a sleep day is named as the night before it', /^ніч \d.*–/.test(todayCell), todayCell);
  const todayCellText = (await page.locator('[data-testid="day-calendar"] button').last().innerText()).trim();
  check('the sleep calendar shows both dates of the night', /^\d{1,2}–\d{1,2}$/.test(todayCellText), todayCellText);

  const sleepTrackerId = await page.evaluate(
    async (id) => (await (await fetch(`/cultivation/habits/${id}`, { credentials: 'include' })).json()).tracker.id,
    habitId
  );
  await page.goto(`${BASE}/tracker/${sleepTrackerId}`, { waitUntil: 'networkidle' });
  const sleepRow = page.locator('[data-testid="recent-logs"] [data-testid="recent-log"]').first();
  await sleepRow.waitFor({ timeout: 10000 });
  const headers = await page.locator('[data-testid="recent-logs"] th').allInnerTexts();
  check(
    'sleep entries are listed by night, bedtime and wake',
    ['Ніч', 'Заснув', 'Підйом', 'Сон'].every((name) =>
      headers.some((text) => text.trim().toLowerCase() === name.toLowerCase())
    ),
    headers.join('|')
  );
  const [nightText, bedText, wakeText] = (await sleepRow.locator('td').allInnerTexts()).map((text) => text.trim());
  const minutes = (text) => Number(text.slice(0, 2)) * 60 + Number(text.slice(3, 5));
  check(
    'a sleep entry spans the night it was slept',
    nightText.includes('–') && (minutes(wakeText) - minutes(bedText) + 1440) % 1440 === 480,
    `${nightText} ${bedText} ${wakeText}`
  );
  const sleepDays = page.locator('[data-testid="habit-days-chart"]');
  await sleepDays.waitFor({ timeout: 10000 });
  const sleepDaysText = await sleepDays.evaluate((node) => node.textContent);
  check(
    'sleep nights are drawn against the hours of the goal',
    sleepDaysText.includes('Ціль: 7–9 год') && (await sleepDays.locator('.recharts-reference-line').count()) === 2,
    sleepDaysText.slice(0, 200)
  );
  check(
    'the days chart replaces the weekday totals',
    !(await page.locator('[data-testid="tracker-charts"]').innerText()).includes('У які дні ви найактивніші')
  );
  await page.goto(`${BASE}/practice/${habitId}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="integration-block"]');

  const criteria = page.locator('[data-testid="integration-block"] li[data-status]');
  const criteriaCount = await criteria.count();
  check('integration criteria are listed', criteriaCount > 0, String(criteriaCount));
  let unverified = 0;
  let badLook = 0;
  for (let i = 0; i < criteriaCount; i += 1) {
    const item = criteria.nth(i);
    const status = await item.getAttribute('data-status');
    const text = await item.innerText();
    if (status === 'untested' || status === 'manual') {
      unverified += 1;
      if (/виконано/.test(text.replace('не виконано', ''))) badLook += 1;
      if (status === 'untested' && !text.includes('не перевірено')) badLook += 1;
      if (status === 'manual' && !text.includes('оцінюєте ви')) badLook += 1;
    }
    if (status === 'met' && !text.includes('виконано')) badLook += 1;
  }
  check('at least one untested/manual criterion is present', unverified > 0, String(unverified));
  check('untested/manual criteria are never shown as met', badLook === 0, String(badLook));

  check('passport view renders', (await page.locator('[data-testid="passport-view"]').innerText()).includes(habitName));
  check(
    'version history lists the first version',
    (await page.locator('[data-testid="version-history"] li').count()) >= 1
  );

  console.log('\n[5] Manual mark and passport edit');
  await page.getByLabel('Статус позначки').selectOption('exception');
  await page.getByLabel('Дата позначки').fill(bedValue.slice(0, 10));
  await page.getByLabel('Причина позначки').fill('Подорож');
  await page.getByRole('button', { name: 'Зберегти позначку' }).click();
  await page.waitForSelector('text=День позначено', { timeout: 10000 });
  check('manual mark saved', true);

  await page.getByRole('button', { name: 'Редагувати паспорт' }).click();
  check(
    'the passport editor has the bedtime limit next to the wake time',
    (await page.getByLabel('Заснути до', { exact: true }).count()) === 1
  );
  await page.getByLabel('Сон до, год', { exact: true }).fill('9.5');
  await page.getByLabel('Причина зміни паспорта').fill('Перевірка');
  await page.getByRole('button', { name: 'Зберегти нову версію' }).click();
  await page.waitForSelector('text=Створено нову версію паспорта', { timeout: 10000 });
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="version-history"] li').length >= 2);
  check('new passport version appears in history', true);

  console.log('\n[6] Direct reload of both routes');
  for (const path of ['/practice', `/practice/${habitId}`]) {
    const response = await page.goto(`${BASE}${path}`, { waitUntil: 'networkidle' });
    const type = response.headers()['content-type'] || '';
    check(`${path} is served as HTML`, type.includes('text/html'), type);
    const selector = path === '/practice' ? 'h1:has-text("Культивація")' : '[data-testid="habit-title"]';
    await page.waitForSelector(selector, { timeout: 10000 });
    const body = (await page.locator('body').innerText()).trim();
    check(`${path} renders the app, not JSON`, !body.startsWith('{') && body.includes('Культивація'));
  }

  console.log('\n[7] Home card and phone width');
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="home-cultivation-card"]', { timeout: 10000 });
  const homeText = await page.locator('[data-testid="home-cultivation-card"]').innerText();
  check(
    "home card shows the rank and no list of today's habits",
    homeText.toLowerCase().includes('ранг') && (await page.locator('[data-testid="home-today-card"]').count()) === 0
  );
  const rankCard = page.locator('[data-testid="home-rank-card"]');
  check('rank has its own card', (await rankCard.innerText()).toLowerCase().includes('ранг культивації'));
  check(
    'home rank card shows the rank emblem and name',
    (await rankCard.locator('[data-rank-emblem]').count()) === 1 &&
      (await rankCard.locator('[data-testid="home-rank-name"]').innerText()).trim().length > 0
  );
  check(
    'rank card does not carry habit actions',
    (await rankCard.getByRole('button', { name: 'Внести сон' }).count()) === 0
  );
  check(
    'home rank card shows only the rank',
    (await rankCard
      .locator('[data-testid="breakthrough"], [data-testid="stage-counts"], [data-testid="stage-timeline"], ol')
      .count()) === 0 && !(await rankCard.innerText()).includes('Прорив')
  );

  await page.setViewportSize({ width: 390, height: 800 });
  for (const path of ['/practice', `/practice/${habitId}`]) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('h1');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(`${path} has no horizontal overflow at 390px`, overflow <= 0, String(overflow));
  }

  console.log('\n[8] Stage change, minimum mode, archive');
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.goto(`${BASE}/practice/${habitId}`, { waitUntil: 'networkidle' });
  const header = page.locator('[data-testid="habit-title"]').locator('xpath=..');
  check(
    'the recovery stage is no longer offered',
    (await page.getByLabel('Новий етап').locator('option[value="recovery"]').count()) === 0
  );
  check(
    'the stage form says stages move by themselves',
    (await page.locator('[data-testid="stage-form"]').innerText()).includes('Етапи змінюються самі')
  );
  await page.getByLabel('Новий етап').selectOption('stabilization');
  await page.getByLabel('Причина зміни етапу').fill('Перевірка етапу');
  await page.getByRole('button', { name: 'Змінити етап', exact: true }).click();
  await page.waitForSelector('text=Етап змінено', { timeout: 10000 });
  await header.locator('text=Стабілізація').waitFor({ timeout: 10000 });
  check('stage change shows the new stage', true);
  check(
    'stage change is recorded as a passport version',
    (await page.locator('[data-testid="version-history"]').innerText()).includes('Перевірка етапу')
  );

  const modeBlock = page.locator('[data-testid="mode-block"]');
  await page.getByLabel('Причина режиму мінімуму').fill('Хвороба');
  await modeBlock.getByRole('button', { name: 'Увімкнути режим мінімуму' }).click();
  await page.waitForSelector('text=Режим мінімуму увімкнено', { timeout: 10000 });
  await header.locator('text=режим мінімуму').waitFor({ timeout: 10000 });
  check('minimum mode badge appears', true);
  check('active mode shows its reason', (await modeBlock.innerText()).includes('Хвороба'));
  await modeBlock.getByRole('button', { name: 'Завершити режим мінімуму' }).click();
  await page.waitForSelector('text=Режим мінімуму завершено', { timeout: 10000 });
  await modeBlock.getByRole('button', { name: 'Увімкнути режим мінімуму' }).waitFor({ timeout: 10000 });
  // The end date is inclusive, so today itself still counts under the minimum.
  check('minimum mode can be ended', !(await modeBlock.innerText()).includes('Діє з'));

  await page.getByRole('button', { name: 'Архівувати звичку' }).click();
  await page.getByRole('button', { name: 'Архівувати', exact: true }).click();
  await page.waitForURL('**/practice', { timeout: 10000 });
  await page.waitForSelector('text=Звичку архівовано', { timeout: 10000 });
  await page.waitForSelector('[data-testid="rank-name"]');
  check(
    'archived habit leaves the pagoda',
    (await page.locator('[data-testid="pagoda-habit"]', { hasText: habitName }).count()) === 0
  );
  await page.goto(`${BASE}/practice/${habitId}`, { waitUntil: 'networkidle' });
  await header.locator('text=в архіві').waitFor({ timeout: 10000 });
  check('archived habit page is marked', true);
  check(
    'archived habit hides write actions',
    (await page
      .locator('[data-testid="mark-form"], [data-testid="mode-block"], [data-testid="stage-form"]')
      .count()) === 0
  );
  await page.getByRole('button', { name: 'Повернути з архіву' }).click();
  await page.waitForSelector('text=Звичку повернено з архіву', { timeout: 10000 });
  await page.locator('[data-testid="mark-form"]').waitFor({ timeout: 10000 });
  check('unarchived habit is writable again', (await header.locator('text=в архіві').count()) === 0);

  console.log('\n[9] Tolerance band and all habits together');
  const workName = `Робота ${Date.now()}`;
  const work = await page.evaluate(async (name) => {
    // Days and clock times are judged in the user's timezone, which another
    // suite may have changed, so "yesterday at 18:30" is built in that zone.
    const { timezone } = await (await fetch('/cultivation/overview', { credentials: 'include' })).json();
    const partsOf = (date) =>
      Object.fromEntries(
        new Intl.DateTimeFormat('en-GB', {
          timeZone: timezone,
          hourCycle: 'h23',
          year: 'numeric',
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit'
        })
          .formatToParts(date)
          .map((part) => [part.type, part.value])
      );
    const now = partsOf(new Date());
    const today = Date.UTC(+now.year, +now.month - 1, +now.day);
    const day = (offset) => new Date(today - offset * 86400000).toISOString().slice(0, 10);
    const guess = today - 86400000 + (18 * 60 + 30) * 60000;
    const seen = partsOf(new Date(guess));
    const shift = Date.UTC(+seen.year, +seen.month - 1, +seen.day, +seen.hour, +seen.minute) - guess;
    const late = new Date(guess - shift);
    const created = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'boolean',
        spec: {
          name,
          description: 'Закрити ноутбук і робочий чат.',
          stage: 'formation',
          start_date: day(3),
          level: { done_by: '18:00' },
          tolerance: { done_by: '19:00' }
        },
        effective_from: day(3),
        reason: 'e2e'
      })
    });
    if (!created.ok) throw new Error(await created.text());
    const habit = await created.json();
    const logged = await fetch(`/trackers/${habit.tracker.id}/logs/`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ amount: 1, timestamp: late.toISOString() })
    });
    if (!logged.ok) throw new Error(await logged.text());
    // Older entries, before the habit started, so the recent-entries table has more than it shows.
    for (let offset = 4; offset < 15; offset += 1) {
      const older = await fetch(`/trackers/${habit.tracker.id}/logs/`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ amount: 1, timestamp: `${day(offset)}T09:00:00Z` })
      });
      if (!older.ok) throw new Error(await older.text());
    }
    const marked = await fetch(`/cultivation/habits/${habit.id}/marks`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ date: day(2), status: 'fail', reason: 'e2e' })
    });
    if (!marked.ok) throw new Error(await marked.text());
    return { id: habit.id, trackerId: habit.tracker.id, day: day(1), failDay: day(2), lateAt: late.toISOString() };
  }, workName);

  await page.goto(`${BASE}/practice/${work.id}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="day-calendar"]');
  const lateCell = page.locator('[data-testid="day-calendar"] button[data-warning="true"]');
  check('late completion inside the tolerance is flagged in the calendar', (await lateCell.count()) === 1);
  check(
    'flagged day still counts as a success',
    (await lateCell.first().getAttribute('data-status')) === 'success' &&
      (await lateCell.first().getAttribute('aria-label')).includes('18:30')
  );
  check(
    'passport shows the tolerance',
    (await page.locator('[data-testid="passport-view"]').innerText()).includes('≤ 19:00')
  );
  check(
    'the habit page says what the habit is about',
    (await page.locator('[data-testid="habit-description"]').innerText()) === 'Закрити ноутбук і робочий чат.'
  );

  const focusHabit = await page.evaluate(async () => {
    const { date } = await (await fetch('/cultivation/overview', { credentials: 'include' })).json();
    const created = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'build',
        spec: { name: 'Фокус e2e', unit: 'хв', stage: 'formation', start_date: date, level: { min_amount: 2.5 } },
        reason: 'e2e timer',
        effective_from: date
      })
    });
    if (!created.ok) throw new Error(await created.text());
    const habit = await created.json();
    return { id: habit.id, trackerId: habit.tracker.id, date };
  });

  await page.evaluate(async (trackerId) => {
    const widgets = [
      { id: 'e2e-timers', type: 'cultivationTimers', title: 'Таймери', config: {} },
      { id: 'e2e-stats', type: 'cultivationStats', title: 'Загальна статистика', config: {} },
      { id: 'e2e-chart', type: 'cultivationChart', title: 'Графік усіх звичок', config: { days: 30 } },
      { id: 'e2e-heat', type: 'cultivationHeatmap', title: 'Загальна теплова карта', config: {} },
      { id: 'e2e-pending', type: 'cultivationPending', title: 'Ще без запису', config: {} },
      { id: 'e2e-habit-heat', type: 'heatmap', title: 'Теплова карта звички', config: { trackerId } }
    ];
    const saved = await fetch('/dashboard/home', {
      method: 'PUT',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        widgets,
        layouts: {
          lg: [
            { i: 'e2e-timers', x: 0, y: 0, w: 12, h: 7 },
            { i: 'e2e-stats', x: 0, y: 7, w: 12, h: 7 }
          ]
        }
      })
    });
    if (!saved.ok) throw new Error(await saved.text());
  }, work.trackerId);
  await page.setViewportSize({ width: 2560, height: 1300 });
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="overall-stats"]', { timeout: 10000 });
  check(
    'overall statistics count the warning',
    Number((await page.locator('[data-testid="stats-warnings"] p').nth(1).innerText()).trim()) >= 1
  );
  check(
    'the chart has a line and a legend entry for the new habit',
    (await page.locator('[data-testid="habits-chart-legend"]').innerText()).includes(workName)
  );
  check(
    'the combined heatmap draws days',
    (await page.locator('[data-testid="habits-heatmap-grid"] [data-date]').count()) >= 7
  );
  check(
    'the combined heatmap marks the failed day',
    (await page
      .locator(`[data-testid="habits-heatmap-grid"] [data-date="${work.failDay}"][data-state="fail"]`)
      .count()) === 1
  );
  const combinedFailTip = await page
    .locator(`[data-testid="habits-heatmap-grid"] [data-date="${work.failDay}"]`)
    .getAttribute('title');
  check(
    'the combined heatmap names successes and failures by icon',
    combinedFailTip.includes('✅') && combinedFailTip.includes('❌') && !/успіх|порушен/.test(combinedFailTip),
    combinedFailTip
  );
  const habitWidgetFail = page.locator(`[data-testid="widget-heatmap"] [data-date="${work.failDay}"]`);
  await habitWidgetFail.waitFor({ timeout: 10000 });
  check("a habit's heatmap widget shows its failed day", (await habitWidgetFail.getAttribute('data-state')) === 'fail');
  const habitWidgetFailTip = await habitWidgetFail.getAttribute('title');
  check(
    "a day's tooltip names a failure by icon",
    habitWidgetFailTip.includes('— ❌') && !habitWidgetFailTip.includes('Порушення'),
    habitWidgetFailTip
  );
  await page.locator('[data-testid="pending-habits"], [data-testid="pending-habits-empty"]').first().waitFor();
  const awaitedNames = await page.evaluate(async () => {
    const overview = await (await fetch('/cultivation/overview', { credentials: 'include' })).json();
    return [...overview.active, ...overview.integrated].filter((habit) => habit.today?.pending).map((h) => h.name);
  });
  const shownNames = await page.locator('[data-testid="pending-habit"] p:first-child').allInnerTexts();
  check(
    'the pending widget lists exactly the habits still awaiting a record',
    JSON.stringify(shownNames) === JSON.stringify(awaitedNames),
    `${JSON.stringify(shownNames)} vs ${JSON.stringify(awaitedNames)}`
  );
  check(
    'the pending widget shows the status only, with nothing to tap',
    (await page
      .locator('[data-testid="pending-habits"] button, [data-testid="pending-habits-empty"] button')
      .count()) === 0
  );
  check('the home page hides the old timer widget', (await page.locator('[data-testid="timer"]').count()) === 0);
  await page.waitForFunction(async () => {
    const layout = await (await fetch('/dashboard/home', { credentials: 'include' })).json();
    return (
      !layout.widgets.some((widget) => widget.type === 'cultivationTimers') &&
      layout.layouts.lg.find((item) => item.i === 'e2e-stats')?.y === 0
    );
  });
  const homeWidth = (await page.locator('[data-testid="home-content"]').boundingBox()).width;
  check('home content is capped on a wide screen', homeWidth <= 1536, String(homeWidth));

  await page.goto(`${BASE}/tracker/${focusHabit.trackerId}`, { waitUntil: 'networkidle' });
  const timerCard = page.locator(
    `[data-testid="tracker-content"] [data-testid="timer"][data-habit-id="${focusHabit.id}"]`
  );
  await timerCard.waitFor({ timeout: 10000 });
  const focusDay = async () =>
    page.evaluate(async ({ id, date }) => {
      const days = await (await fetch(`/cultivation/habits/${id}/days`, { credentials: 'include' })).json();
      return days.find((item) => item.date === date)?.status;
    }, focusHabit);
  await timerCard.locator('[data-testid="timer-toggle"]').click();
  await page.waitForSelector(`[data-testid="timer"][data-habit-id="${focusHabit.id}"][data-running="true"]`);
  await page.waitForTimeout(1500);
  check('a started timer counts', (await timerCard.locator('[data-testid="timer-clock"]').innerText()) !== '0:00');
  await timerCard.locator('[data-testid="timer-toggle"]').click();
  await page.waitForSelector(`[data-testid="timer"][data-habit-id="${focusHabit.id}"][data-running="false"]`);
  const pausedTimer = await page.evaluate(async (id) => {
    const timers = await (await fetch('/cultivation/timers', { credentials: 'include' })).json();
    return timers.find((item) => item.habit_id === id);
  }, focusHabit.id);
  check(
    'a pause writes the run',
    pausedTimer?.logged_minutes > 0 && !pausedTimer?.running,
    JSON.stringify(pausedTimer)
  );
  const focusTodayCell = page.locator(`[data-testid="tracker-heatmap"] [data-date="${focusHabit.date}"]`);
  await page
    .waitForSelector(`[data-testid="tracker-heatmap"] [data-date="${focusHabit.date}"][data-state="open"]`, {
      timeout: 5000
    })
    .catch(() => {});
  check(
    "today's run below the goal is shown as going on, not as a failure",
    (await focusDay()) === 'open' &&
      (await focusTodayCell.getAttribute('data-state')) === 'open' &&
      (await focusTodayCell.getAttribute('title')).includes('Триває'),
    `${await focusDay()} ${await focusTodayCell.getAttribute('data-state')} ${await focusTodayCell.getAttribute('title')}`
  );
  const timerSlider = timerCard.locator('[data-testid="timer-slider"]');
  await timerSlider.focus();
  const timerPut = () =>
    page.waitForResponse((response) => response.url().includes('/timer') && response.request().method() === 'PUT');
  const originalBox = await timerCard.boundingBox();
  const sliderBox = await timerSlider.boundingBox();
  const sliderY = sliderBox.y + sliderBox.height / 2;
  const sliderEndX = sliderBox.x + sliderBox.width - 2;
  let sliderWrites = 0;
  const countSliderWrites = (request) => {
    if (request.method() === 'PUT' && request.url().endsWith(`/habits/${focusHabit.id}/timer`)) sliderWrites += 1;
  };
  page.on('request', countSliderWrites);
  await page.mouse.move(sliderBox.x + 8, sliderY);
  await page.mouse.down();
  await page.mouse.move(sliderEndX, sliderY, { steps: 12 });
  await page.waitForTimeout(750);
  check('a mouse drag only previews the value until release', sliderWrites === 0);
  check(
    'the timer card stays in place during the slider drag',
    JSON.stringify(await timerCard.boundingBox()) === JSON.stringify(originalBox)
  );
  await page.mouse.move(sliderEndX, sliderY + 45, { steps: 6 });
  const [dragResponse] = await Promise.all([timerPut(), page.mouse.up()]);
  check(
    'releasing outside saves the fractional goal exactly once',
    dragResponse.ok() && sliderWrites === 1 && (await dragResponse.json()).logged_minutes === 2.5
  );
  page.off('request', countSliderWrites);
  await timerCard
    .getByTestId('timer-status')
    .filter({ hasText: /^Виконано$/ })
    .waitFor();
  check('the slider at the goal makes the day done', (await focusDay()) === 'success');
  check('the timer shows the share of the goal', (await timerCard.getByTestId('timer-percent').innerText()) === '100%');
  check(
    'the timer slider takes the width of the card',
    (await timerSlider.boundingBox()).width >= (await timerCard.boundingBox()).width * 0.5
  );
  await page.waitForFunction(
    () =>
      document
        .querySelector('[role="progressbar"][aria-label="Прогрес за поточний період"]')
        ?.getAttribute('aria-valuenow') === '100'
  );
  check(
    'the timer card stays in place after the drag',
    JSON.stringify(await timerCard.boundingBox()) === JSON.stringify(originalBox)
  );

  await page.setViewportSize({ width: 390, height: 840 });
  check('the timer fits the habit page on a phone', (await timerCard.boundingBox()).width <= 390);
  await Promise.all([timerPut(), timerSlider.press('Home')]);
  check('the slider moved back makes the day not done', (await focusDay()) === 'no_data');
  check('the share is back to zero', (await timerCard.getByTestId('timer-percent').innerText()) === '0%');
  await page.setViewportSize({ width: 2560, height: 1300 });

  await page.evaluate(async ({ id }) => {
    const response = await fetch(`/cultivation/habits/${id}/timer`, {
      method: 'PUT',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ minutes: 2.45 })
    });
    if (!response.ok) throw new Error(await response.text());
  }, focusHabit);
  await page.reload({ waitUntil: 'networkidle' });
  await timerCard.getByTestId('timer-toggle').click();
  await timerCard
    .getByTestId('timer-status')
    .filter({ hasText: /^Виконано$/ })
    .waitFor({ timeout: 12000 });
  check(
    'the habit timer stops at its goal automatically',
    (await focusDay()) === 'success' && (await timerCard.getAttribute('data-running')) === 'false'
  );

  // Presence check: the setting is saved on the habit's timer; the question, its desktop
  // notification and the stopped run are checked on a stubbed timer list.
  const [checkResponse] = await Promise.all([
    page.waitForResponse((response) => response.url().endsWith(`/habits/${focusHabit.id}/timer/check`)),
    timerCard.getByTestId('timer-check').selectOption('20')
  ]);
  check(
    'the timer card sets how often to ask whether the user still works',
    checkResponse.ok() &&
      (await checkResponse.json()).check_minutes === 20 &&
      (await timerCard.getByTestId('timer-check').inputValue()) === '20'
  );
  await page.addInitScript(() => {
    window.__notices = [];
    window.Notification = class {
      static get permission() {
        return localStorage.getItem('e2e-notifications') || 'granted';
      }
      static requestPermission() {
        return Promise.resolve('granted');
      }
      constructor(title, options = {}) {
        Object.assign(this, { title, ...options, closed: false });
        window.__notices.push(this);
      }
      close() {
        this.closed = true;
      }
    };
  });
  const askedId = 9101;
  const minutesFromNow = (minutes) => new Date(Date.now() + minutes * 60000).toISOString();
  const stubTimer = (fields) => ({
    habit_id: askedId,
    name: 'Глибока робота e2e',
    unit: 'хв',
    date: focusHabit.date,
    goal_minutes: 120,
    logged_minutes: 10,
    running: true,
    started_at: minutesFromNow(-21),
    elapsed_seconds: 21 * 60,
    done: false,
    paused_habit: false,
    check_minutes: 20,
    check_at: minutesFromNow(-1),
    check_answer_by: minutesFromNow(4),
    missed_at: null,
    ...fields
  });
  let stubbed = [stubTimer({})];
  const answers = [];
  await page.route('**/cultivation/timers', (route) => route.fulfill({ json: stubbed }));
  await page.route(`**/cultivation/habits/${askedId}/timer/**`, (route) => {
    answers.push(new URL(route.request().url()).pathname.split('/').pop());
    stubbed = [stubTimer({ check_at: minutesFromNow(20), check_answer_by: minutesFromNow(25) })];
    return route.fulfill({ json: stubbed[0] });
  });
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  const prompt = page.locator(`[data-testid="presence-check"][data-habit-id="${askedId}"]`);
  await prompt.waitFor({ timeout: 10000 });
  const notices = () =>
    page.evaluate(() => window.__notices.map(({ title, body, closed }) => ({ title, body, closed })));
  check(
    'a due question is asked on any page, in the tab title and as a desktop notification',
    (await prompt.innerText()).includes('Глибока робота e2e') &&
      (await page.title()).startsWith('Ви ще працюєте?') &&
      (await notices()).length === 1 &&
      (await notices())[0].body.includes('Глибока робота e2e'),
    JSON.stringify(await notices())
  );
  await page.evaluate(() => window.__notices[0].onclick());
  await prompt.waitFor({ state: 'detached', timeout: 5000 });
  check(
    'a click on the notification answers the question',
    answers.join() === 'confirm' && (await notices())[0].closed && !(await page.title()).startsWith('Ви ще'),
    `${answers} ${await page.title()}`
  );
  stubbed = [stubTimer({})];
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('timers-changed', { detail: {} })));
  await prompt.waitFor({ timeout: 5000 });
  await prompt.getByTestId('presence-stop').click();
  await prompt.waitFor({ state: 'detached', timeout: 5000 });
  check('the user can stop the timer from the question', answers.join() === 'confirm,pause', String(answers));
  stubbed = [stubTimer({})];
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('timers-changed', { detail: {} })));
  await prompt.waitFor({ timeout: 5000 });
  const missedAt = minutesFromNow(-1);
  stubbed = [stubTimer({ running: false, check_at: null, check_answer_by: null, missed_at: missedAt })];
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('timers-changed', { detail: {} })));
  await prompt.waitFor({ state: 'detached', timeout: 5000 });
  const stoppedToast = page.locator('.app-toast', { hasText: 'Таймер «Глибока робота e2e» зупинено' });
  await stoppedToast.waitFor({ timeout: 5000 });
  check(
    'a run stopped for want of an answer is reported once, in the app and on the desktop',
    (await notices()).filter((notice) => notice.title === 'Таймер зупинено').length === 1,
    JSON.stringify(await notices())
  );
  await page.unroute(`**/cultivation/habits/${askedId}/timer/**`);
  stubbed = [
    stubTimer({ habit_id: focusHabit.id, running: false, check_at: null, check_answer_by: null, missed_at: missedAt })
  ];
  await page.goto(`${BASE}/tracker/${focusHabit.trackerId}`, { waitUntil: 'networkidle' });
  await timerCard.waitFor({ timeout: 10000 });
  check(
    'the timer card says the run stopped without an answer',
    (await timerCard.getByTestId('timer-check-status').innerText()).includes('не підтвердили'),
    await timerCard.getByTestId('timer-check-status').innerText()
  );
  await stoppedToast.waitFor({ timeout: 5000 });
  const reportedOnce = (await notices()).filter((notice) => notice.title === 'Таймер зупинено').length;
  await page.reload({ waitUntil: 'networkidle' });
  await timerCard.waitFor({ timeout: 10000 });
  await page.waitForTimeout(500);
  check(
    'a run stopped while no page asked is reported too, and only once',
    reportedOnce === 1 && (await notices()).filter((notice) => notice.title === 'Таймер зупинено').length === 0,
    JSON.stringify(await notices())
  );
  const blockedHint = timerCard.getByTestId('timer-check-blocked');
  const hintWhenAllowed = await blockedHint.count();
  await page.evaluate(() => localStorage.setItem('e2e-notifications', 'denied'));
  await page.reload({ waitUntil: 'networkidle' });
  await blockedHint.waitFor({ timeout: 5000 });
  check(
    'the timer card says when the browser blocks the notifications',
    hintWhenAllowed === 0 && (await blockedHint.innerText()).includes('блокує сповіщення')
  );
  await page.evaluate(() => localStorage.removeItem('e2e-notifications'));
  await page.unroute('**/cultivation/timers');

  await page.goto(`${BASE}/tracker/${work.trackerId}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="tracker-heatmap"]');
  check('a yes/no habit has no timer', (await page.locator('[data-testid="timer"]').count()) === 0);
  const weekly = await page.evaluate(async () => {
    const { date } = await (await fetch('/cultivation/overview', { credentials: 'include' })).json();
    const since = new Date(`${date}T12:00:00Z`);
    since.setUTCDate(since.getUTCDate() - 20);
    const start = since.toISOString().slice(0, 10);
    const created = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'boolean',
        spec: { name: 'Щотижня e2e', stage: 'formation', start_date: start, weekdays: [3] },
        reason: 'e2e weekly',
        effective_from: start
      })
    });
    if (!created.ok) throw new Error(await created.text());
    return (await created.json()).tracker.id;
  });
  await page.goto(`${BASE}/tracker/${weekly}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="tracker-heatmap"] [data-date]');
  const weeklyCells = await page
    .locator('[data-testid="tracker-heatmap"] [data-date]')
    .evaluateAll((nodes) => nodes.map((node) => ({ date: node.dataset.date, state: node.dataset.state || '' })));
  const wednesday = (value) => new Date(`${value}T12:00:00Z`).getUTCDay() === 3;
  check(
    'a weekly habit has one heatmap cell a week, on its day',
    weeklyCells.length >= 24 &&
      weeklyCells.length <= 26 &&
      weeklyCells.every((cell) => cell.state === 'upcoming' || wednesday(cell.date)),
    JSON.stringify(weeklyCells.slice(-4))
  );

  const { date: browserToday } = await (await page.request.get(`${BASE}/cultivation/overview`)).json();
  const friday = new Date(`${browserToday}T12:00:00Z`);
  friday.setUTCDate(friday.getUTCDate() - ((friday.getUTCDay() + 2) % 7) - 7);
  const isoDay = (offset) => new Date(friday.getTime() + offset * 86400000).toISOString().slice(0, 10);
  const [fri, sat, sun, mon] = [0, 1, 2, 3].map(isoDay);
  const postScheduleFixture = async (path, data) => {
    const response = await page.request.post(`${BASE}${path}`, { data });
    if (!response.ok()) throw new Error(await response.text());
    return response.json();
  };
  const weekdayHabit = await postScheduleFixture('/cultivation/habits', {
    kind: 'build',
    effective_from: fri,
    spec: {
      name: `Робочі дні ${Date.now()}`,
      start_date: fri,
      stage: 'formation',
      weekdays: [1, 2, 3, 4, 5],
      strict_weekdays: true,
      unit: 'хв',
      level: { min_amount: 60 }
    }
  });
  for (const [day, amount] of [
    [fri, 70],
    [sat, 95],
    [sun, 17],
    [mon, 65]
  ]) {
    await postScheduleFixture(`/trackers/${weekdayHabit.tracker.id}/logs/`, { timestamp: `${day}T12:00:00Z`, amount });
  }
  await postScheduleFixture(`/cultivation/habits/${weekdayHabit.id}/marks`, {
    date: sun,
    status: 'fail',
    reason: 'Позначка за вихідний'
  });
  await page.goto(`${BASE}/tracker/${weekdayHabit.tracker.id}`, { waitUntil: 'networkidle' });
  const weekdayMap = page.getByTestId('tracker-heatmap');
  const cellOn = (day) => weekdayMap.locator(`[data-date="${day}"]`);
  await cellOn(sun).waitFor();
  const [satTip, sunTip] = await Promise.all([cellOn(sat).getAttribute('title'), cellOn(sun).getAttribute('title')]);
  check(
    'strict tracker heatmap leaves above- and below-goal weekend logs neutral and visible',
    (await cellOn(fri).getAttribute('data-state')) === 'success' &&
      (await cellOn(mon).getAttribute('data-state')) === 'success' &&
      (await cellOn(sat).getAttribute('data-state')) === 'off_schedule' &&
      (await cellOn(sun).getAttribute('data-state')) === 'off_schedule' &&
      satTip?.includes('За розкладом вихідний · 95,0 хв') &&
      sunTip?.includes('За розкладом вихідний · 17,0 хв'),
    `${satTip} / ${sunTip}`
  );
  const weekendMark = page.getByTestId('recent-log').filter({ hasText: 'Позначка за вихідний' });
  check(
    'a weekend mark is visible with a neutral label',
    (await weekendMark.innerText()).includes('За розкладом вихідний')
  );
  await page.goto(`${BASE}/practice/${weekdayHabit.id}`, { waitUntil: 'networkidle' });
  const offCells = page.getByTestId('day-calendar').locator('[data-status="off_schedule"]');
  await offCells.first().waitFor();
  check('the habit calendar displays off-schedule days', (await offCells.count()) >= 2);

  const weekday = new Date(`${browserToday}T12:00:00Z`).getUTCDay() || 7;
  await postScheduleFixture(`/cultivation/habits/${weekdayHabit.id}/versions`, {
    patch: { weekdays: [1, 2, 3, 4, 5].filter((day) => day !== weekday) },
    reason: 'Перевірка таймера у вихідний'
  });
  await postScheduleFixture(`/trackers/${weekdayHabit.tracker.id}/logs/`, {
    timestamp: `${browserToday}T08:00:00Z`,
    amount: 90
  });
  await page.goto(`${BASE}/tracker/${weekdayHabit.tracker.id}`, { waitUntil: 'networkidle' });
  await page.getByTestId('timer-status').waitFor();
  check(
    'the tracker timer displays an off-schedule day even above the goal',
    (await page.getByTestId('timer-status').innerText()) === 'За розкладом вихідний' &&
      (await page.getByTestId('timer-clock').innerText()) === '1:30:00'
  );

  await page.goto(`${BASE}/tracker/${work.trackerId}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="tracker-heatmap"]');
  const [heatmapCard, daysCard] = await page
    .locator('[data-testid="tracker-charts"] > div')
    .evaluateAll((nodes) => nodes.slice(0, 2).map((node) => node.getBoundingClientRect().toJSON()));
  check(
    'tracker charts sit side by side on a wide screen',
    Math.abs(heatmapCard.top - daysCard.top) < 2 && daysCard.left > heatmapCard.left,
    JSON.stringify([heatmapCard, daysCard])
  );
  const heatmapWidth = (await page.locator('[data-testid="tracker-heatmap"]').boundingBox()).width;
  check(
    'the heatmap fills its card',
    heatmapWidth > heatmapCard.width * 0.6,
    `${heatmapWidth} of ${heatmapCard.width}`
  );
  const habitCard = page.locator('[data-testid="tracker-habit-card"]');
  await habitCard.waitFor({ timeout: 10000 });
  const habitCardText = await habitCard.innerText();
  check(
    "a habit's tracker page shows its goal and tolerance",
    ['≤ 18:00', '≤ 19:00'].every((text) => habitCardText.includes(text)),
    habitCardText
  );
  check(
    'the description is shown once, in the tracker header',
    (await page.locator('[data-testid="tracker-content"]').innerText()).split('Закрити ноутбук і робочий чат.')
      .length === 2
  );
  check(
    "the habit card links to the habit's page",
    (await habitCard.getByRole('link', { name: 'Паспорт і керування' }).getAttribute('href')) === `/practice/${work.id}`
  );
  const recentLogs = page.locator('[data-testid="recent-logs"] [data-testid="recent-log"]');
  check(
    'recent entries are a table of the ten newest',
    (await recentLogs.count()) === 10,
    String(await recentLogs.count())
  );
  const failRow = page.locator(`[data-testid="recent-logs"] [data-testid="recent-log"][data-mark="fail"]`);
  check(
    'a day marked as failed is listed as not done, with its reason',
    (await failRow.count()) === 1 && /Не виконано\s+e2e/.test(await failRow.innerText()),
    (await failRow.count()) ? await failRow.innerText() : 'no row'
  );
  const newestTime = await page.evaluate(
    (iso) => new Date(iso).toLocaleTimeString('uk-UA', { hour: '2-digit', minute: '2-digit' }),
    work.lateAt
  );
  check(
    'the newest entry comes first',
    (await recentLogs.first().locator('td').nth(1).innerText()).trim() === newestTime,
    `${await recentLogs.first().innerText()} vs ${newestTime}`
  );
  const chartsText = await page.locator('[data-testid="tracker-charts"]').innerText();
  check(
    "a habit's tracker shows a success and failure map, not regularity",
    chartsText.includes('Теплова карта успіхів і порушень') && !chartsText.includes('Теплова карта регулярності')
  );
  const workDays = page.locator('[data-testid="habit-days-chart"]');
  await page.waitForSelector('[data-testid="habit-days-chart"] .recharts-reference-line', { state: 'attached' });
  const workLegend = await workDays.locator('[data-testid="threshold-legend"]').innerText();
  check(
    'a yes/no habit compares its days with the goal, not weekday totals',
    !(await page.locator('[data-testid="tracker-charts"]').innerText()).includes('У які дні ви найактивніші') &&
      workLegend.includes('Ціль: до 18:00') &&
      workLegend.includes('Допуск: до 19:00') &&
      (await workDays.locator('.recharts-reference-line').count()) === 2,
    workLegend
  );
  check(
    'a day judged without a time is drawn pale and explained',
    (await workDays.locator('[data-testid="unknown-time-note"]').count()) === 1 &&
      (await workDays.locator('path.recharts-rectangle[fill-opacity="0.35"]').count()) === 1
  );
  const failCell = page.locator(`[data-testid="tracker-heatmap"] [data-date="${work.failDay}"]`);
  check(
    'the tracker heatmap paints the failed day red',
    (await failCell.getAttribute('data-state')) === 'fail' &&
      (await failCell.getAttribute('class')).includes('bg-rose-500'),
    await failCell.getAttribute('class')
  );
  const lateDay = page.locator(`[data-testid="tracker-heatmap"] [data-date="${work.day}"]`);
  check(
    'a day inside the tolerance is a success with a warning',
    (await lateDay.getAttribute('data-state')) === 'success' &&
      (await lateDay.getAttribute('class')).includes('bg-amber-400'),
    await lateDay.getAttribute('class')
  );
  check(
    'the tracker heatmap legend names the day states',
    ['Успіх', 'Порушення', 'У допуску'].every((label) => chartsText.includes(label))
  );

  console.log('\n[7b] State maps on the habit page');
  const contentText = await page.locator('[data-testid="tracker-content"]').innerText();
  check(
    "a habit's page leaves out streaks, regularity and the progress history",
    !/Серії|Регулярність|Історія прогресу/.test(contentText) &&
      (await page.locator('[data-testid="tracker-history"]').count()) === 0
  );
  const maps = page.locator('[data-testid="habit-state-maps"]');
  await maps.locator('[data-testid="state-map-levels"]').waitFor();
  const workHabit = await page.evaluate(
    async (id) => (await fetch(`/cultivation/habits/${id}?history_days=0`, { credentials: 'include' })).json(),
    work.id
  );
  const stageNode = maps.locator('[data-testid="state-map-stages"] [data-testid="state-node"][data-current="true"]');
  const levelNode = maps.locator('[data-testid="state-map-levels"] [data-testid="state-node"][data-current="true"]');
  check(
    "the state maps light the habit's stage and level",
    (await stageNode.count()) === 1 &&
      (await stageNode.getAttribute('data-state')) === workHabit.machine.stages.current &&
      workHabit.machine.stages.current === workHabit.stage &&
      (await levelNode.getAttribute('data-state')) === String(workHabit.ladder.current),
    `${await stageNode.getAttribute('data-state')} vs ${workHabit.stage}`
  );
  const litFrom = await maps
    .locator('[data-testid="state-map-stages"] [data-testid="state-arc"][data-open="true"]')
    .evaluateAll((nodes) => nodes.map((node) => node.dataset.from));
  check(
    'only the arrows out of the current state are lit',
    litFrom.length > 0 && litFrom.every((from) => from === workHabit.stage),
    JSON.stringify(litFrom)
  );
  const settle = workHabit.machine.stages.transitions.find(
    (arc) => arc.from === 'formation' && arc.to === 'stabilization'
  ).events[0];
  await maps.locator('[data-testid="state-arc"][data-from="formation"][data-to="stabilization"] .sm-hit').hover({
    force: true
  });
  const stateTip = page.getByTestId('state-tip');
  await stateTip.waitFor();
  // The tooltip keeps a value and its unit together with no-break spaces.
  const settleText = (await stateTip.innerText()).replace(/\u00a0/g, ' ');
  check(
    'hovering an arrow shows its condition and the value now',
    settle.condition.startsWith('за ') &&
      settleText.includes(settle.condition) &&
      settleText.includes(`зараз: ${settle.now}`),
    settleText
  );
  check(
    "an arrow's tooltip names success by icon",
    settle.condition.includes('✅ ≥') && !/успіх/i.test(settleText),
    settleText
  );
  await page.mouse.move(5, 5);
  await stateTip.waitFor({ state: 'detached' });
  await maps.locator('[data-testid="state-arc"][data-from="formation"][data-to="failed"]').focus();
  check('the keyboard reaches an arrow and shows its condition', (await stateTip.innerText()).includes('термін'));
  await maps.locator('[data-testid="state-arc"][data-from="stabilization"][data-to="integrated"] text').click();
  check('a tap on an arrow shows its condition', (await stateTip.innerText()).includes('інтеграція'));
  await page.mouse.move(5, 5);
  await maps.locator('[data-testid="state-arc"][data-from="stabilization"][data-to="integrated"]').blur();
  await stateTip.waitFor({ state: 'detached' });
  // A rung's goal and tolerance open below the short level map: nothing may cut them off.
  const rung = maps.locator('[data-testid="state-map-levels"] [data-testid="state-node"][data-state="1"]');
  await rung.hover();
  await stateTip.waitFor();
  const rungFit = await page.evaluate(() => {
    const tip = document.querySelector('[data-testid="state-tip"]').getBoundingClientRect();
    const node = document
      .querySelector('[data-testid="state-map-levels"] [data-testid="state-node"][data-state="1"] circle')
      .getBoundingClientRect();
    const inside = tip.top >= 0 && tip.left >= 0 && tip.bottom <= innerHeight && tip.right <= innerWidth;
    const beside = tip.top >= node.bottom - 1 || tip.bottom <= node.top + 1;
    return { inside, beside, height: tip.height };
  });
  check(
    "a rung's tooltip is whole and beside its circle",
    rungFit.inside && rungFit.beside && rungFit.height > 40 && (await stateTip.innerText()).includes('ціль: ≤ 18:00'),
    JSON.stringify(rungFit)
  );
  await page.mouse.move(5, 5);
  await stateTip.waitFor({ state: 'detached' });
  const wideViewport = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 840 });
  const phoneFit = await page.evaluate(() => {
    const card = document.querySelector('[data-testid="habit-state-maps"]');
    return { right: card.getBoundingClientRect().right, inside: card.scrollWidth <= card.clientWidth + 1 };
  });
  check(
    'the state maps fit a phone and scroll inside their card',
    phoneFit.right <= 390 && phoneFit.inside,
    JSON.stringify(phoneFit)
  );
  await page.setViewportSize({ width: 2200, height: 1000 });
  // Where the maps stand in their card: rows by top, each map's scale, and the room left and right of each row.
  const stateMapRows = () =>
    page.evaluate(() => {
      const card = document.querySelector('[data-testid="habit-state-maps"]');
      const style = getComputedStyle(card);
      const box = card.getBoundingClientRect();
      const left = box.left + parseFloat(style.paddingLeft);
      const right = box.right - parseFloat(style.paddingRight);
      const figures = [...card.querySelectorAll('figure')].map((figure) => {
        const svg = figure.querySelector('svg');
        const scroller = svg.parentElement.parentElement;
        return {
          id: svg.dataset.testid,
          ...figure.getBoundingClientRect().toJSON(),
          scale: svg.getBoundingClientRect().width / svg.viewBox.baseVal.width,
          scrolls: scroller.scrollWidth > scroller.clientWidth + 1
        };
      });
      const rows = Object.values(Object.groupBy(figures, (at) => Math.round(at.top)));
      return {
        order: figures.map((at) => at.id),
        rows: rows.length,
        scales: figures.map((at) => +at.scale.toFixed(3)),
        scrolls: figures.some((at) => at.scrolls),
        gaps: rows.map((row) => [Math.round(row[0].left - left), Math.round(right - row[row.length - 1].right)])
      };
    });
  const sideBySide = (fit) =>
    fit.rows === 1 &&
    fit.order.join() === 'state-map-stages,state-map-levels' &&
    Math.abs(fit.scales[0] - fit.scales[1]) < 0.01 &&
    fit.scales[0] <= 1.5 &&
    !fit.scrolls &&
    fit.gaps.every(([before, after]) => Math.abs(before - after) <= 2);
  const wideFit = await stateMapRows();
  check(
    'on a wide card the state maps grow and stand side by side, at one scale, in the middle',
    sideBySide(wideFit) && wideFit.scales[0] > 1,
    JSON.stringify(wideFit)
  );
  await page.setViewportSize(wideViewport);

  const laterTrackerId = await page.evaluate(async () => {
    const start = new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10);
    const created = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'boolean',
        spec: { name: `Пізніше ${Date.now()}`, stage: 'formation', start_date: start },
        reason: 'e2e'
      })
    });
    if (!created.ok) throw new Error(await created.text());
    return (await created.json()).tracker.id;
  });
  await page.goto(`${BASE}/tracker/${laterTrackerId}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="tracker-heatmap"]');
  const laterCharts = await page.locator('[data-testid="tracker-charts"]').innerText();
  check(
    'a habit that has not started yet already shows the success and failure map',
    laterCharts.includes('Теплова карта успіхів і порушень') && laterCharts.includes('Порушення'),
    laterCharts.slice(0, 200)
  );

  const steps = await page.evaluate(async () => {
    const day = (offset) => new Date(Date.now() - offset * 86400000).toISOString().slice(0, 10);
    const created = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'build',
        spec: {
          name: `Кроки ${Date.now()}`,
          unit: 'кроків',
          stage: 'formation',
          start_date: day(6),
          level: { min_amount: 5000 },
          tolerance: { min_amount: 4000 },
          minimum: { min_amount: 3000 }
        },
        effective_from: day(6),
        reason: 'e2e'
      })
    });
    if (!created.ok) throw new Error(await created.text());
    const habit = await created.json();
    // Noon UTC stays on the same calendar day in any nearby timezone.
    for (const [offset, amount] of [
      [3, 6000],
      [2, 4500],
      [1, 1000]
    ]) {
      const logged = await fetch(`/trackers/${habit.tracker.id}/logs/`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ amount, timestamp: `${day(offset)}T12:00:00Z` })
      });
      if (!logged.ok) throw new Error(await logged.text());
    }
    return habit.tracker.id;
  });
  await page.goto(`${BASE}/tracker/${steps}`, { waitUntil: 'networkidle' });
  const stepsDays = page.locator('[data-testid="habit-days-chart"]');
  await stepsDays.waitFor({ timeout: 10000 });
  await page.waitForSelector('[data-testid="habit-days-chart"] .recharts-reference-line', { state: 'attached' });
  const fills = await stepsDays
    .locator('path.recharts-rectangle')
    .evaluateAll((bars) => bars.map((bar) => bar.getAttribute('fill')));
  check(
    'each day is a bar coloured by its result',
    ['#10b981', '#fbbf24', '#f43f5e'].every((fill) => fills.includes(fill)),
    fills.join(',')
  );
  const stepsText = await stepsDays.evaluate((node) => node.textContent);
  check(
    'the goal and the tolerance are drawn as lines',
    (await stepsDays.locator('.recharts-reference-line').count()) === 2 &&
      /Ціль: ≥ 5\s?000 кроків/.test(stepsText) &&
      /Допуск: ≥ 4\s?000 кроків/.test(stepsText),
    stepsText.slice(0, 200)
  );
  check(
    'the lines are named in a legend, not over the bars',
    (await stepsDays.locator('.recharts-reference-line text').count()) === 0 &&
      (await stepsDays.locator('[data-testid="threshold-legend"] li').count()) === 2
  );
  check(
    'the steps tracker has no weekday totals',
    !(await page.locator('[data-testid="tracker-charts"]').innerText()).includes('У які дні ви найактивніші')
  );

  await page.goto(`${BASE}/practice/${work.id}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-testid="calendar-block"]');
  const [todayBox, calendarBox] = await Promise.all(
    ['today-block', 'calendar-block'].map((id) => page.locator(`[data-testid="${id}"]`).boundingBox())
  );
  check('habit page uses two columns on a wide screen', Math.abs(todayBox.y - calendarBox.y) < 2);
  await page.setViewportSize({ width: 1400, height: 900 });

  console.log('\n[10] Levels');
  const stamp = Date.now();
  const plainName = `Без драбини ${stamp}`;
  const ladderName = `Драбина ${stamp}`;
  const created = await page.evaluate(
    async ({ plain, ladder }) => {
      const post = async (spec) => {
        const response = await fetch('/cultivation/habits', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ kind: 'boolean', spec, reason: 'e2e' })
        });
        if (!response.ok) throw new Error(await response.text());
        const habit = await response.json();
        return { id: habit.id, trackerId: habit.tracker.id };
      };
      return {
        plain: await post({ name: plain, stage: 'formation', level: { done_by: '18:00' } }),
        ladder: await post({
          name: ladder,
          stage: 'formation',
          level: { done_by: '17:00' },
          levels: [
            { name: 'Старт', level: { done_by: '18:00' } },
            { name: 'Раніше', level: { done_by: '17:00' } }
          ],
          current_level: 2
        })
      };
    },
    { plain: plainName, ladder: ladderName }
  );

  await page.goto(`${BASE}/practice/${created.plain.id}`, { waitUntil: 'networkidle' });
  const ladderBlock = page.locator('[data-testid="ladder-block"]');
  await ladderBlock.waitFor({ timeout: 10000 });
  check('the habit page has a Рівні block', (await ladderBlock.locator('h2').innerText()).trim() === 'Рівні');
  check(
    'a habit without a ladder has no level buttons',
    (await ladderBlock.getByRole('button', { name: /рівень/ }).count()) === 0
  );
  check(
    'a habit without a ladder shows no level badge',
    (await page.locator('[data-testid="level-badge"]').count()) === 0
  );

  await page.getByRole('button', { name: 'Редагувати паспорт' }).click();
  await page.getByRole('button', { name: 'Додати драбину рівнів' }).click();
  check(
    'the first rung starts from the current level',
    (await page.getByLabel('Рівень 1: Виконати до', { exact: true }).inputValue()) === '18:00'
  );
  await page.getByRole('button', { name: 'Додати рівень', exact: true }).click();
  await page.getByLabel('Назва рівня 2', { exact: true }).fill('Раніше');
  await page.getByLabel('Рівень 2: Виконати до', { exact: true }).fill('17:00');
  await page.getByLabel('Причина зміни паспорта').fill('Драбина');
  await page.getByRole('button', { name: 'Зберегти нову версію' }).click();
  await page.waitForSelector('text=Створено нову версію паспорта', { timeout: 10000 });
  await ladderBlock.locator('[data-testid="ladder-level"]').nth(1).waitFor({ timeout: 10000 });
  const rungs = await ladderBlock.locator('[data-testid="ladder-level"]').allInnerTexts();
  check(
    'a ladder can be added in the passport editor',
    rungs.length === 2 && rungs[1].includes('Рівень 2'),
    rungs.join('|')
  );
  check(
    'the ladder shows the rung name and requirement',
    rungs[1].includes('Раніше') && rungs[1].includes('17:00'),
    rungs[1]
  );
  check(
    'the first rung is the current one',
    (await ladderBlock.locator('[data-testid="ladder-level"][data-current="true"]').innerText()).includes('Рівень 1')
  );
  check(
    'a habit with several levels shows the level badge',
    (await page.locator('[data-testid="level-badge"]').first().innerText()).trim() === 'Рівень 1'
  );
  check(
    'the level cannot go up before the habit is integrated',
    await ladderBlock.getByRole('button', { name: 'Підвищити рівень' }).isDisabled()
  );
  check(
    'the hint says why',
    (await ladderBlock.locator('[data-testid="upgrade-blocker"]').innerText()).includes('лише інтегрованій')
  );
  check(
    'the first level cannot go down',
    await ladderBlock.getByRole('button', { name: 'Знизити рівень' }).isDisabled()
  );

  await page.goto(`${BASE}/practice/${created.ladder.id}`, { waitUntil: 'networkidle' });
  await ladderBlock.waitFor({ timeout: 10000 });
  check(
    'the second rung is the current one',
    (await ladderBlock.locator('[data-testid="ladder-level"][data-current="true"]').innerText()).includes('Рівень 2')
  );
  await ladderBlock.getByLabel('Причина зміни рівня').fill('Перевірка рівня');
  await ladderBlock.getByRole('button', { name: 'Знизити рівень' }).click();
  await page.waitForSelector('text=Рівень знижено', { timeout: 10000 });
  await page.waitForFunction(() =>
    document
      .querySelector('[data-testid="ladder-block"] [data-testid="ladder-level"][data-current="true"]')
      ?.textContent.includes('Рівень 1')
  );
  check('lowering the level moves the highlight to level 1', true);
  const changesText = await ladderBlock.locator('[data-testid="level-changes"]').innerText();
  check(
    'the level change is listed with its reason',
    changesText.includes('2 → 1') && changesText.includes('Перевірка рівня'),
    changesText
  );
  const upgradeNote = await ladderBlock.locator('[data-testid="upgrade-note"]').innerText();
  check(
    'the upgrade note says the new level starts a new formation',
    upgradeNote.includes('почне формування нового рівня') && upgradeNote.includes('рахуватиметься на рівні 1'),
    upgradeNote
  );
  await page.goto(`${BASE}/tracker/${created.ladder.trackerId}`, { waitUntil: 'networkidle' });
  const ladderCard = page.locator('[data-testid="tracker-habit-card"]');
  await ladderCard.waitFor({ timeout: 10000 });
  // The card's heading is uppercase, so its rendered text reads «РІВЕНЬ 1»; the badge's own text does not.
  check(
    "the tracker's habit card shows the level",
    (await ladderCard.locator('[data-testid="level-badge"]').textContent()) === 'Рівень 1'
  );

  console.log('\n[11] Failed formation');
  const failedName = `Провал ${stamp}`;
  const failed = await page.evaluate(async (name) => {
    const start = new Date(Date.now() - 20 * 86400000).toISOString().slice(0, 10);
    const response = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'boolean',
        spec: { name, stage: 'formation', start_date: start, level: { done_by: '18:00' } },
        effective_from: start,
        reason: 'e2e'
      })
    });
    if (!response.ok) throw new Error(await response.text());
    const habit = await response.json();
    return { id: habit.id, trackerId: habit.tracker.id, attempt: habit.attempt };
  }, failedName);
  check('the API reports a failed formation', Boolean(failed.attempt?.failed_on), JSON.stringify(failed.attempt));

  await page.goto(`${BASE}/practice/${failed.id}`, { waitUntil: 'networkidle' });
  const decision = page.locator('[data-testid="attempt-decision"]');
  await decision.waitFor({ timeout: 10000 });
  const decisionText = await decision.innerText();
  check(
    'the decision block explains the failure',
    decisionText.includes('Формування не вдалося') && decisionText.includes('не дійшла до стабілізації'),
    decisionText
  );
  check(
    'the decision block offers a new attempt',
    (await decision.getByRole('button', { name: 'Нова спроба' }).count()) === 1
  );

  const failedEntry = page.locator('[data-testid="attempt-failed"]', { hasText: failedName });
  await failedEntry.first().waitFor({ timeout: 10000 });
  check('the sidebar marks the tracker with the failed formation', (await failedEntry.count()) >= 1);
  check(
    'the failed formation is marked in red',
    (await failedEntry.first().getAttribute('class')).includes('bg-rose-50') &&
      (await decision.getAttribute('class')).includes('bg-rose-50')
  );

  await decision.getByLabel('Причина рішення').fill('Нова спроба після перерви');
  await decision.getByRole('button', { name: 'Нова спроба' }).click();
  await page.waitForSelector('text=Нову спробу розпочато', { timeout: 10000 });
  await decision.waitFor({ state: 'detached', timeout: 10000 });
  check('the decision block disappears after a new attempt', (await decision.count()) === 0);
  await page.locator('[data-testid="attempt-day"]').waitFor({ timeout: 10000 });
  check(
    'the attempt day is shown after the new attempt',
    (await page.locator('[data-testid="attempt-day"]').innerText()).includes('Спроба: день')
  );
  await page.waitForFunction(
    (name) =>
      ![...document.querySelectorAll('[data-testid="attempt-failed"]')].some((el) => el.textContent.includes(name)),
    failedName,
    { timeout: 10000 }
  );
  check('the sidebar highlight is gone after a new attempt', true);

  // A record changes what the maps measure, and they follow it without a reload.
  await page.goto(`${BASE}/tracker/${failed.trackerId}`, { waitUntil: 'networkidle' });
  const settleSelector =
    '[data-testid="habit-state-maps"] [data-testid="state-arc"][data-from="formation"][data-to="stabilization"]';
  await page.locator(settleSelector).waitFor({ timeout: 10000 });
  const settleBefore = await page.locator(settleSelector).getAttribute('aria-label');
  await page.getByRole('button', { name: 'Позначити виконаним' }).click();
  await page.waitForFunction(
    ([selector, old]) => document.querySelector(selector)?.getAttribute('aria-label') !== old,
    [settleSelector, settleBefore],
    { timeout: 10000 }
  );
  const settleAfter = await page.locator(settleSelector).getAttribute('aria-label');
  check(
    'a record updates the state maps without a reload',
    settleBefore.includes('зараз: оцінено 0 дн.') && settleAfter.includes('зараз: оцінено 1 дн.'),
    `${settleBefore} → ${settleAfter}`
  );

  console.log('\n[12] Levels by streak');
  const streakName = `Серія ${stamp}`;
  const streakHabit = await page.evaluate(async (name) => {
    const start = new Date(Date.now() - 16 * 86400000).toISOString().slice(0, 10);
    const response = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'quit',
        spec: {
          name,
          start_date: start,
          levels: [
            { streak_days: 7 },
            { streak_days: 14 },
            { streak_days: 30 },
            { streak_days: 60 },
            { streak_days: 90 }
          ]
        },
        effective_from: start,
        reason: 'e2e'
      })
    });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }, streakName);

  await page.goto(`${BASE}/practice/${streakHabit.id}`, { waitUntil: 'networkidle' });
  const streakBlock = page.locator('[data-testid="ladder-block"]');
  await streakBlock.waitFor({ timeout: 10000 });
  check(
    'the streak ladder reaches level 2 by itself',
    (await streakBlock.locator('[data-testid="ladder-level"][data-current="true"]').innerText()).includes('Рівень 2')
  );
  check(
    'the habit badge shows level 2',
    (await page.locator('[data-testid="level-badge"]').first().innerText()).trim() === 'Рівень 2'
  );
  const autoText = await streakBlock.locator('[data-testid="auto-level"]').innerText();
  check('the next level is automatic and mentions 30 days', autoText.includes('30'), autoText);
  check(
    'there is no upgrade button for an automatic level',
    (await streakBlock.getByRole('button', { name: 'Підвищити рівень' }).count()) === 0
  );
  const streakViewport = page.viewportSize();
  await page.setViewportSize({ width: 2200, height: 1000 });
  await page.goto(`${BASE}/tracker/${streakHabit.tracker.id}`, { waitUntil: 'networkidle' });
  await page.locator('[data-testid="state-map-levels"]').waitFor();
  const longFit = await stateMapRows();
  check("a long ladder's map still stands beside the stage map", sideBySide(longFit), JSON.stringify(longFit));
  await page.setViewportSize(streakViewport);
  await page.goto(`${BASE}/practice/${streakHabit.id}`, { waitUntil: 'networkidle' });
  check(
    'the new level starts in formation',
    (await page.locator('[data-testid="habit-header"], body').first().innerText()).includes('Формування')
  );

  console.log('\n[13] Active and all habits in the menu');
  const sidebar = page.locator('.app-sidebar');
  const activeTab = sidebar.getByRole('button', { name: /^Активні/ });
  const allTab = sidebar.getByRole('button', { name: /^Усі/ });
  check('the menu shows active habits by default', (await activeTab.getAttribute('aria-pressed')) === 'true');
  check(
    'the menu has no personal or group tabs',
    (await sidebar.getByRole('button', { name: /^(Особисті|Групові)/ }).count()) === 0
  );
  await page.evaluate(async (trackerId) => {
    const response = await fetch(`/trackers/${trackerId}/stop`, { method: 'PUT', credentials: 'include' });
    if (!response.ok) throw new Error(await response.text());
  }, streakHabit.tracker.id);
  await page.reload({ waitUntil: 'networkidle' });
  const pausedEntry = sidebar.locator('button', { hasText: streakName });
  check('a paused habit is hidden among the active ones', (await pausedEntry.count()) === 0);
  await allTab.click();
  await pausedEntry.first().waitFor({ timeout: 10000 });
  check('a paused habit is listed among all habits', (await pausedEntry.count()) >= 1);

  console.log('\n[14] Paused habit');
  const pausedName = `Пауза ${stamp}`;
  const paused = await page.evaluate(async (name) => {
    const response = await fetch('/cultivation/habits', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'boolean',
        spec: { name, stage: 'formation', level: { done_by: '18:00' } },
        reason: 'e2e'
      })
    });
    if (!response.ok) throw new Error(await response.text());
    const habit = await response.json();
    return { id: habit.id, trackerId: habit.tracker.id };
  }, pausedName);
  const setTrackerState = (action) =>
    page.evaluate(
      async ({ trackerId, action: verb }) => {
        const response = await fetch(`/trackers/${trackerId}/${verb}`, { method: 'PUT', credentials: 'include' });
        return response.ok;
      },
      { trackerId: paused.trackerId, action }
    );

  check('the tracker can be paused', await setTrackerState('stop'));
  await page.goto(`${BASE}/practice/${paused.id}`, { waitUntil: 'networkidle' });
  await page.locator('[data-testid="habit-paused"]').first().waitFor({ timeout: 10000 });
  check('the habit page shows the paused badge', (await page.locator('[data-testid="habit-paused"]').count()) >= 1);
  check('the habit page explains the pause', (await page.locator('[data-testid="habit-paused-note"]').count()) === 1);
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  const pausedCard = page.locator('[data-testid="pagoda-habit"]', { hasText: pausedName });
  await pausedCard.first().waitFor({ timeout: 10000 });
  check(
    'the pagoda marks the paused habit',
    (await pausedCard.first().locator('[data-testid="habit-paused"]').count()) === 1
  );

  check('the tracker can be resumed', await setTrackerState('start'));
  await page.goto(`${BASE}/practice/${paused.id}`, { waitUntil: 'networkidle' });
  await page.locator('[data-testid="habit-content"]').waitFor({ timeout: 10000 });
  check('the paused badge is gone after resuming', (await page.locator('[data-testid="habit-paused"]').count()) === 0);
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  const resumedCard = page.locator('[data-testid="pagoda-habit"]', { hasText: pausedName });
  await resumedCard.first().waitFor({ timeout: 10000 });
  check(
    'the pagoda paused mark is gone after resuming',
    (await resumedCard.first().locator('[data-testid="habit-paused"]').count()) === 0
  );

  console.log('\n[15] Menu groups by stage');
  const lowName = `Група А ${stamp}`;
  const highName = `Група Я ${stamp}`;
  const plannedName = `Група план ${stamp}`;
  await page.evaluate(
    async ({ low, high, planned }) => {
      const post = async (spec) => {
        const response = await fetch('/cultivation/habits', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ kind: 'boolean', spec, reason: 'e2e' })
        });
        if (!response.ok) throw new Error(await response.text());
      };
      const levels = [{ level: { done_by: '18:00' } }, { level: { done_by: '17:00' } }];
      // The names sort the other way round, so only the level can put the second habit first.
      await post({ name: low, stage: 'formation', level: { done_by: '18:00' }, levels, current_level: 1 });
      await post({ name: high, stage: 'formation', level: { done_by: '17:00' }, levels, current_level: 2 });
      const future = new Date(Date.now() + 10 * 86400000).toISOString().slice(0, 10);
      await post({ name: planned, stage: 'planned', start_date: future, level: { done_by: '18:00' } });
    },
    { low: lowName, high: highName, planned: plannedName }
  );
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await allTab.click();
  const formationGroup = sidebar.locator('[data-testid="sidebar-stage-group"][data-stage="formation"]');
  await formationGroup.getByRole('button', { name: highName }).waitFor({ timeout: 10000 });
  const formationNames = await formationGroup.locator('ul li button').allInnerTexts();
  const highAt = formationNames.findIndex((text) => text.includes(highName));
  const lowAt = formationNames.findIndex((text) => text.includes(lowName));
  check('both habits are in the Формування group', highAt >= 0 && lowAt >= 0, formationNames.join(' | '));
  check('the higher level is listed first', highAt < lowAt, formationNames.join(' | '));
  const plannedGroup = sidebar.locator('[data-testid="sidebar-stage-group"][data-stage="planned"]');
  await plannedGroup.getByRole('button', { name: plannedName }).waitFor({ timeout: 10000 });
  check('a planned habit is in its own group', (await plannedGroup.innerText()).toLowerCase().includes('заплановані'));

  console.log('\n[16] Cultivation scheme');
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  const scheme = page.locator('[data-testid="cultivation-scheme"]');
  await scheme.waitFor({ timeout: 10000 });
  const { rank } = await page.evaluate(async () =>
    (await fetch('/cultivation/overview', { credentials: 'include' })).json()
  );
  const tiers = scheme.locator('[data-testid="scheme-tier"]');
  const tierIndexes = await tiers.evaluateAll((items) => items.map((item) => Number(item.dataset.index)));
  check('the scheme draws a tier for every rank', tierIndexes.length === rank.ladder.length, tierIndexes.join(','));
  check(
    'the scheme runs from the top rank down to the first',
    tierIndexes[0] === rank.ladder.length - 1 && tierIndexes.at(-1) === 0,
    tierIndexes.join(',')
  );
  const hereTier = scheme.locator('[data-testid="scheme-tier"][aria-current="step"]');
  const hereIndex = (await hereTier.count()) === 1 ? Number(await hereTier.getAttribute('data-index')) : null;
  check('the scheme marks the current rank', hereIndex === rank.index, `${hereIndex} vs ${rank.index}`);
  const schemeName = (await scheme.locator('[data-testid="scheme-rank-name"]').innerText()).trim();
  check('the scheme names the current rank', schemeName === rank.name, schemeName);
  const starsOnText = await scheme.evaluate((element) => {
    const lines = [...element.querySelectorAll('.cs-head h2, .cs-head p, .cs-tower p, .cs-realm span')].flatMap(
      (line) => {
        const range = document.createRange();
        range.selectNodeContents(line);
        return [...range.getClientRects()];
      }
    );
    return [...element.querySelectorAll('.cs-star')].filter((star) => {
      if (getComputedStyle(star).visibility === 'hidden') return false;
      const box = star.getBoundingClientRect();
      const x = box.left + box.width / 2;
      const y = box.top + box.height / 2;
      return lines.some((line) => x > line.left && x < line.right && y > line.top && y < line.bottom);
    }).length;
  });
  check('no star shows through the scheme text', starsOnText === 0, String(starsOnText));
  if (rank.next) {
    const schemeBreak = await scheme.locator('[data-testid="scheme-breakthrough"]').innerText();
    const schemePercent = await scheme.locator('[data-testid="scheme-breakthrough-percent"]').innerText();
    check(
      'the scheme shows Прорив to the next rank',
      schemePercent.trim() === `${rank.next.breakthrough}%` && schemeBreak.includes(rank.next.name),
      schemeBreak
    );
    check(
      "the next rank's tier is marked",
      (await scheme
        .locator(`[data-testid="scheme-tier"][data-index="${rank.next.index}"]`)
        .getAttribute('data-state')) === 'next'
    );
  }

  // A fall from a higher rank is stubbed: the tiers between the current rank and the peak are lost, not
  // passed, and a rank is dated by the climb to it, the current one by the fall.
  await page.route('**/cultivation/overview', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const { ladder } = body.rank;
    body.rank = {
      ...body.rank,
      index: 2,
      name: ladder[2].name,
      peak_index: 4,
      peak_name: ladder[4].name,
      next: { ...ladder[3], progress: [], breakthrough: 40 },
      history: [
        { date: '2026-01-05', from: 0, to: 1 },
        { date: '2026-01-10', from: 1, to: 4 },
        { date: '2026-01-20', from: 4, to: 2 }
      ]
    };
    await route.fulfill({ response, json: body });
  });
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  await scheme.waitFor({ timeout: 10000 });
  const fallStates = await tiers.evaluateAll((items) => items.map((item) => item.dataset.state).reverse());
  check(
    'a fall marks the passed, current, next, lost and future tiers',
    fallStates.slice(0, 6).join(',') === 'passed,passed,current,next,lost,future',
    fallStates.join(',')
  );
  check(
    'the scheme names the highest rank reached',
    (await scheme.innerText()).includes(`найвищий: ${rank.ladder[4].name}`)
  );
  check(
    'the stubbed Прорив is shown',
    (await scheme.locator('[data-testid="scheme-breakthrough-percent"]').innerText()).trim() === '40%'
  );
  const tierText = (index) => scheme.locator(`[data-testid="scheme-tier"][data-index="${index}"]`).innerText();
  check(
    'a passed rank is dated by the climb to it',
    (await tierText(1)).includes('досягнуто 5 січ.'),
    await tierText(1)
  );
  check(
    'the first rank, never climbed to, is only passed',
    (await tierText(0)).includes('пройдено'),
    await tierText(0)
  );
  check('the current rank is dated by the fall to it', (await tierText(2)).includes('з 20 січ.'), await tierText(2));
  check('a lost rank is dated by the climb to it', (await tierText(4)).includes('досягали 10 січ.'), await tierText(4));
  check('the next rank, reached before, says so', (await tierText(3)).includes('уже досягали'), await tierText(3));
  await page.unroute('**/cultivation/overview');

  // The first integrated habit is still missing, even if its readiness is 99%.
  await page.route('**/cultivation/overview', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const { ladder } = body.rank;
    body.rank = {
      ...body.rank,
      index: 3,
      name: ladder[3].name,
      peak_index: 3,
      peak_name: ladder[3].name,
      next: {
        ...ladder[4],
        progress: [{ label: 'Інтегровані звички', have: 0, need: 1, fraction: 0.99, done: false }],
        breakthrough: 99
      }
    };
    await route.fulfill({ response, json: body });
  });
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  await scheme.waitFor({ timeout: 10000 });
  check(
    'the next tier shows readiness and the actual count of integrated habits',
    (await tierText(4)).includes('готовність 99% · інтегровані звички 0/1') &&
      (await hereTier.getAttribute('data-index')) === '3',
    await tierText(4)
  );
  const rankCardText = await practiceRank.innerText();
  check(
    'the rank card calls 99% readiness and shows zero integrated habits',
    rankCardText.includes('Готовність до прориву') &&
      /Інтегровані звички\s*\(0 з 1\)\s*· готовність 99%/.test(rankCardText),
    rankCardText
  );
  await page.unroute('**/cultivation/overview');

  console.log('\n[17] Habit pagoda');
  // A stubbed spread: the floor follows the level (above the fifth stays on the fifth), the tier the stage.
  const stubHabit = (id, name, stage, level, extra = {}) => ({
    id,
    name,
    stage,
    stage_label: stage,
    paused: false,
    readiness: null,
    ladder: { current: level, count: Math.max(level, 3), levels: [] },
    attempt: { failed_on: null },
    today: null,
    ...extra
  });
  const spread = [
    stubHabit(9001, 'Тест: формування 1', 'formation', 1, { readiness: 0.999 }),
    stubHabit(9002, 'Тест: стабілізація 3', 'stabilization', 3, { readiness: 0.5 }),
    stubHabit(9003, 'Тест: інтегрована 7', 'integrated', 7),
    stubHabit(9004, 'Тест: провал', 'formation', 2, { readiness: 0.2, attempt: { failed_on: '2026-01-15' } }),
    stubHabit(9005, 'Тест: заплановано', 'planned', 1),
    stubHabit(9006, 'Тест: довга назва звички вище п’ятого рівня', 'formation', 6, {
      readiness: 0.5,
      paused: true,
      attempt: { failed_on: '2026-01-20' }
    }),
    stubHabit(9007, 'Тест: інтегрована 1', 'integrated', 1, { stage_label: 'Інтегрована' })
  ];
  await page.route('**/cultivation/overview', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.active = spread.filter((habit) => ['formation', 'stabilization'].includes(habit.stage));
    body.integrated = spread.filter((habit) => habit.stage === 'integrated');
    body.planned = spread.filter((habit) => habit.stage === 'planned');
    body.warnings = [];
    await route.fulfill({ response, json: body });
  });
  await page.goto(`${BASE}/practice`, { waitUntil: 'networkidle' });
  const pagoda = page.locator('[data-testid="habit-pagoda"]');
  await pagoda.waitFor({ timeout: 10000 });
  const places = await pagoda
    .locator('[data-testid="pagoda-habit"]')
    .evaluateAll((items) =>
      Object.fromEntries(
        items.map((item) => [
          item.dataset.habitId,
          `${item.closest('[data-testid="pagoda-floor"]')?.dataset.floor ?? 'ground'}/${
            item.closest('[data-testid="pagoda-chamber"]')?.dataset.stage ?? '-'
          }`
        ])
      )
    );
  check(
    'each habit sits on the floor of its level, in the tier of its stage',
    places['9001'] === '1/formation' &&
      places['9002'] === '3/stabilization' &&
      places['9003'] === '5/beyond' &&
      places['9006'] === '5/beyond' &&
      places['9007'] === '1/integrated' &&
      places['9004'] === '2/formation' &&
      places['9005'] === 'ground/-',
    JSON.stringify(places)
  );
  const tokenText = (id) => pagoda.locator(`[data-testid="pagoda-habit"][data-habit-id="${id}"]`).innerText();
  check(
    '99.9% readiness is shown as 99%, never as ready',
    (await tokenText(9001)).includes('99%'),
    await tokenText(9001)
  );
  check(
    'a habit above the fifth level shows its level',
    (await tokenText(9003)).includes('р. 7'),
    await tokenText(9003)
  );
  check('the top floor says it holds higher levels', (await pagoda.innerText()).includes('Рівень 5+'));
  check('a failed attempt is marked', (await tokenText(9004)).includes('провал'), await tokenText(9004));
  const tierOrder = async (floor) =>
    (
      await pagoda
        .locator(`[data-testid="pagoda-floor"][data-floor="${floor}"] [data-testid="pagoda-chamber"]`)
        .evaluateAll((items) => items.map((item) => item.dataset.stage))
    ).join(',');
  check(
    'tiers run from formation at the bottom up to integrated',
    (await tierOrder(1)) === 'integrated,stabilization,formation',
    await tierOrder(1)
  );
  check(
    'the final tier is labeled Інтегровані and an integrated habit has no readiness percent',
    (await pagoda.locator('[data-floor="1"] [data-stage="integrated"] .pg-chamber-label').innerText()) ===
      'Інтегровані' && (await pagoda.locator('[data-habit-id="9007"] [data-testid="pagoda-percent"]').count()) === 0
  );
  check(
    'the stabilization token names Інтегрована as its next stage',
    (await pagoda.locator('[data-habit-id="9002"] a').getAttribute('title')).includes('готовність до «Інтегрована» 50%')
  );
  check(
    'levels above the fifth get a tier over the fifth storey, so a level-up never leads down',
    (await tierOrder(5)) === 'beyond,integrated,stabilization,formation',
    await tierOrder(5)
  );
  for (const width of [390, 1000]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(200);
    const narrowest = await pagoda
      .locator('.pg-name')
      .evaluateAll((items) => Math.min(...items.map((item) => item.getBoundingClientRect().width)));
    check(`habit names keep their width at ${width}px`, narrowest >= 48, String(narrowest));
  }
  await page.setViewportSize({ width: 1400, height: 900 });
  check(
    'floors without habits show no tiers',
    (await pagoda.locator('[data-testid="pagoda-floor"][data-floor="4"] [data-testid="pagoda-chamber"]').count()) === 0
  );
  await pagoda.locator('[data-testid="pagoda-habit"][data-habit-id="9002"] a').click();
  await page.waitForURL('**/practice/9002', { timeout: 10000 });
  check('a pagoda habit opens its own page', true);
  await page.unroute('**/cultivation/overview');

  check('no console errors', consoleErrors.length === 0, consoleErrors.join(' | '));
} catch (error) {
  failures.push(`Unhandled: ${error.message}`);
  console.log(`  FAIL  unhandled: ${error.stack || error.message}`);
} finally {
  await browser.close();
}

console.log(failures.length ? `\n${failures.length} FAILED` : '\nALL PASSED');
process.exit(failures.length ? 1 : 0);
