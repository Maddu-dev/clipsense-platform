import { expect, test } from '@playwright/test';

test('home page communicates value and navigates to samples and dashboard', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { level: 1 })).toContainText(
    'Turn raw video into searchable, chaptered knowledge',
  );
  await expect(page.getByText('01 · TRANSCRIBE')).toBeVisible();
  await expect(page.getByText('02 · SUMMARIZE')).toBeVisible();
  await expect(page.getByText('03 · SEARCH & SEEK')).toBeVisible();

  await page.getByTestId('explore-samples').click();
  await expect(page).toHaveURL(/\/library$/);
  await expect(page.getByRole('heading', { name: 'Video Library' })).toBeVisible();

  await page.getByRole('link', { name: 'Dashboard' }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole('heading', { name: 'Processing Dashboard' })).toBeVisible();
});
