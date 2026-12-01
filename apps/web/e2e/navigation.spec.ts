import { expect, test, type Page } from '@playwright/test';
import { ids, mockApi } from './api';

// Pages read their place (tab, chat, passage) when they start. These cover
// the ways a place changes while the page is already open: a deep link, a
// plain link or palette hit to another place in the same page, Back and
// Forward, and an old address that now redirects.

const course = `/courses/${ids.course}`;
const source = `${course}/sources/${ids.source}`;

test.beforeEach(async ({ page }) => {
  await mockApi(page);
});

/** Follow an ordinary in-app link, the way a search result or an answer's
 * "open" link is followed. */
async function followLink(page: Page, href: string): Promise<void> {
  await page.evaluate((target) => {
    const link = document.createElement('a');
    link.href = target;
    link.textContent = 'test link';
    link.id = 'test-link';
    document.body.append(link);
  }, href);
  await page.click('#test-link');
}

const query = (page: Page, name: string) => new URL(page.url()).searchParams.get(name);
const selectedTab = (page: Page) => page.locator('[role=tablist] [role=tab][aria-selected=true]').first();

test('an assistant deep link opens that thread and keeps it in the address', async ({ page }) => {
  await page.goto(`/assistant?chat=${ids.threads[1]}`);
  await expect(page.getByRole('heading', { name: ids.threadTitles[1] }).or(page.locator('main').getByText(ids.threadTitles[1]).first())).toBeVisible();
  await expect.poll(() => query(page, 'chat')).toBe(ids.threads[1]);
});

test('a link to another assistant thread switches to it, and Back returns', async ({ page }) => {
  await page.goto(`/assistant?chat=${ids.threads[0]}`);
  await expect.poll(() => query(page, 'chat')).toBe(ids.threads[0]);
  await expect(page.locator('main').getByText(ids.threadTitles[0]).first()).toBeVisible();
  await followLink(page, `/assistant?chat=${ids.threads[1]}`);
  await expect.poll(() => query(page, 'chat')).toBe(ids.threads[1]);
  await page.goBack();
  await expect.poll(() => query(page, 'chat')).toBe(ids.threads[0]);
});

test('a palette hit for a chat of the open course opens it, and Back restores the tab', async ({ page }) => {
  await page.goto(course);
  await expect(selectedTab(page)).toContainText('Chat');
  await expect.poll(() => query(page, 'chat')).toBe(ids.chats[0]);

  await page.getByRole('tab', { name: /Sources/ }).click();
  await expect.poll(() => query(page, 'tab')).toBe('sources');

  await page.keyboard.press('Control+k');
  await page.keyboard.type('osmosis');
  await page
    .locator('[role=listbox] [role=option]')
    .filter({ hasText: ids.chatTitles[1] })
    .filter({ hasNotText: 'Ask Stacks' })
    .first()
    .click();
  await expect(selectedTab(page)).toContainText('Chat');
  await expect.poll(() => query(page, 'chat')).toBe(ids.chats[1]);
  await expect(page.locator('main h2').filter({ hasText: ids.chatTitles[1] })).toBeVisible();

  await page.goBack();
  await expect(selectedTab(page)).toContainText('Sources');
  await expect.poll(() => query(page, 'chat')).toBe(ids.chats[0]);

  await page.goForward();
  await expect(selectedTab(page)).toContainText('Chat');
  await expect.poll(() => query(page, 'chat')).toBe(ids.chats[1]);
});

test('a link to another tab of the open course shows that tab', async ({ page }) => {
  await page.goto(course);
  await expect(selectedTab(page)).toContainText('Chat');
  await followLink(page, `${course}?tab=memory`);
  await expect(selectedTab(page)).toContainText('Memory');
  await expect.poll(() => query(page, 'tab')).toBe('memory');
});

test('a link to another passage of the open source moves to it', async ({ page }) => {
  const [first, second] = ids.chunks;
  await page.goto(`${source}?chunk=${first}`);
  await expect(page.getByText('Browse source passages').or(page.locator('main pre, main ol').first())).toBeVisible();
  const requested: string[] = [];
  page.on('request', (request) => {
    const match = request.url().match(/\/chunks\/([^/?]+)/);
    if (match) requested.push(match[1]);
  });
  await followLink(page, `${source}?chunk=${second}`);
  await expect.poll(() => requested).toContain(second);
  await expect.poll(() => query(page, 'chunk')).toBe(second);
});

test('the old course artifacts address opens the Artifacts tab', async ({ page }) => {
  await page.goto(`${course}/artifacts`);
  await expect(selectedTab(page)).toContainText('Artifacts');
  await expect.poll(() => query(page, 'tab')).toBe('artifacts');
});
