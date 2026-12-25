import { expect, test } from '@playwright/test';

test('dashboard and upload page clearly report offline GPU and prevent stuck jobs', async ({
  page,
}) => {
  await page.goto('/dashboard');
  await expect(page.getByTestId('gpu-offline-banner')).toContainText(
    'Live GPU processing is currently offline.',
  );
  await expect(page.getByTestId('queue-depth')).toBeVisible();
  await expect(page.getByText('mock-cpu').or(page.getByText('CPU mock worker is active'))).toBeVisible();

  await page.goto('/upload');
  await expect(page.getByTestId('upload-offline-banner')).toContainText(
    'Live GPU processing is currently offline.',
  );
  await expect(page.getByTestId('submit-upload')).toBeDisabled();
});
