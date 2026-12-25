import { expect, test } from '@playwright/test';

const SAMPLE_ID = '00000000-0000-0000-0000-000000000001';

test('library lists seeded sample with thumbnail, duration, status, and topic filtering', async ({
  page,
}) => {
  await page.goto('/library');
  const card = page.getByTestId(`video-card-${SAMPLE_ID}`);
  await expect(card).toBeVisible();
  await expect(card.getByRole('img')).toHaveAttribute('src', /clipsense-intro\.jpg/);
  await expect(card).toContainText('0:24');
  await expect(card.getByTestId('status-ready')).toBeVisible();

  await page.getByTestId('library-search').fill('no-such-video');
  await expect(page.getByText('No videos match your search.')).toBeVisible();
  await page.getByRole('button', { name: 'Clear filters' }).click();

  await card.getByRole('button', { name: 'Filter by topic pgvector' }).click();
  await expect(card).toBeVisible();
  await expect(page.getByRole('button', { name: /Topic: pgvector/ })).toBeVisible();
});
