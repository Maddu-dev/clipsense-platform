import { expect, test } from '@playwright/test';

const SAMPLE_ID = '00000000-0000-0000-0000-000000000001';

test('workspace plays video, searches keyword & semantic transcripts, and click-to-seeks', async ({
  page,
}) => {
  await page.goto(`/videos/${SAMPLE_ID}`);
  const player = page.getByTestId('video-player');
  await expect(player).toBeVisible();
  await expect(page.getByRole('heading', { name: 'AI Summary' })).toBeVisible();
  await expect(page.getByText('faster-whisper-small (precomputed)')).toBeVisible();
  await expect(page.getByText('v1.0.0').or(page.getByText('1.0.0'))).toBeVisible();

  await expect
    .poll(() => player.evaluate((v: HTMLVideoElement) => v.duration))
    .toBeGreaterThan(20);

  // Click chapter 1 -> seeks to 6s
  await page.getByTestId('chapter-1').click();
  await expect.poll(() => player.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeCloseTo(6, 0);

  // Keyword search -> pgvector at 12s
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('mode=keyword') && r.url().includes('pgvector')),
    page.getByTestId('transcript-search').fill('pgvector'),
  ]);
  const seg2 = page.getByTestId('segment-2');
  await expect(seg2).toBeVisible();
  await seg2.click();
  await expect.poll(() => player.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeCloseTo(12, 0);

  // Semantic search -> upgrades at 18s
  await page.getByTestId('mode-semantic').click();
  await Promise.all([
    page.waitForResponse(
      (r) => r.url().includes('mode=semantic') && r.url().includes('how%20upgrades'),
    ),
    page.getByTestId('transcript-search').fill('how upgrades keep browsing online'),
  ]);
  const seg3 = page.getByTestId('segment-3');
  await expect(seg3).toBeVisible();
  await seg3.click();
  await expect.poll(() => player.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeCloseTo(18, 0);
  await expect(seg3).toHaveClass(/active/);
});
