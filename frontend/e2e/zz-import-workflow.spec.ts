import { expect, test } from '@playwright/test';
import { tmpdir } from 'node:os';
import path from 'node:path';

test('recurring alias suggestions are preselected, shown at approval and reversible', async ({ page }) => {
  await page.route('**/api/import/analyze', async (route) => {
    const identity = {
      canonical_group_id: 'synthetic-import-profile', display_name: 'Synthetic Browser Import',
      aliases: 1, transactions: 2, alias_names: ['synthetic browser import legacy'],
      category_status: 'unanimous', category: 'Utilities', categories: [{ category: 'Utilities', aliases: 1 }],
    };
    await route.fulfill({ json: {
      batch_id: 'synthetic-import',
      files: [{ filename: 'synthetic.xlsx', kind: 'statement', provider: 'synthetic', status: 'ready', parsed: 1, new_rows: 1, reconciliation: { status: 'matched' } }],
      display_identities: [identity],
      categories: ['Utilities'],
      merchants: [{
        merchant_normalized: 'synthetic browser import', merchant_raw: 'Synthetic Browser Import',
        needs_review: true, transactions: 1, amount: 30, providers: ['synthetic'],
        first_date: '2030-12-10', last_date: '2030-12-10',
        recurring_options: {
          [identity.canonical_group_id]: { display_name: identity.display_name, cadence: 'Monthly', suggested: true, revision: '2030-11-10T00:00:00Z' },
        },
      }],
      new_transactions: [{ merchant_normalized: 'synthetic browser import', merchant: 'Synthetic Browser Import', transaction_date: '2030-12-10', amount: 30 }],
      exact_duplicates: [], possible_duplicates: [], pending_transactions: [], coverage_warnings: [], upload_errors: [],
    } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Manage data' }).click();
  await page.getByRole('menuitem', { name: /Import statements/ }).click();
  const dialog = page.getByRole('dialog', { name: 'Import statements' });
  await dialog.locator('input[type="file"]').setInputFiles(path.join(tmpdir(), 'clearspend-browser-e2e-statement.xlsx'));
  const next = dialog.getByRole('button', { name: 'Continue' });
  await next.click();
  const membership = dialog.getByRole('checkbox', { name: /Add to Synthetic Browser Import recurring profile/ });
  await expect(membership).toBeChecked();
  await next.click();
  await next.click();
  const approval = dialog.getByText('Recurring profiles to update', { exact: true });
  await expect(approval).toBeVisible();
  await dialog.getByRole('button', { name: /Merchants/ }).click();
  await membership.uncheck();
  await next.click();
  await next.click();
  await expect(dialog.getByRole('button', { name: 'Approve & import' })).toBeVisible();
  await expect(approval).toHaveCount(0);
});

test('all five import stages review and commit a synthetic statement', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Manage data' }).click();
  await page.getByRole('menuitem', { name: /Import statements/ }).click();

  const dialog = page.getByRole('dialog', { name: 'Import statements' });
  await expect(dialog).toBeVisible();
  const steps = dialog.getByRole('navigation', { name: 'Import steps' });
  await expect(steps.getByRole('button', { name: /1 File/ })).toHaveClass(/active/);
  await expect(dialog.locator('input[type="file"]')).not.toHaveAttribute('multiple');
  await dialog.locator('input[type="file"]').setInputFiles(path.join(tmpdir(), 'clearspend-browser-e2e-statement.xlsx'));

  await expect(steps.getByRole('button', { name: /2 Checks/ })).toHaveClass(/active/);
  await expect(dialog.getByText('clearspend-browser-e2e-statement.xlsx staged. Nothing was added to the database.')).toBeVisible();
  await expect(dialog.locator('.import-metrics')).toContainText('Parsed rows1');
  await expect(dialog.locator('.import-metrics')).toContainText('Confirmed new1');
  await expect(dialog.getByText('No exact duplicates found.')).toBeVisible();
  await expect(dialog.getByText('No uncertain matches need review.')).toBeVisible();
  await dialog.getByRole('button', { name: 'Continue' }).click();

  await expect(steps.getByRole('button', { name: /3 Merchants/ })).toHaveClass(/active/);
  const merchantRow = dialog.locator('.merchant-decisions tbody tr', { hasText: 'Synthetic Browser Import' });
  await expect(merchantRow).toBeVisible();
  await merchantRow.locator('td').nth(2).getByRole('combobox').selectOption('create');
  await merchantRow.locator('td').nth(3).getByRole('combobox').selectOption('Utilities');
  await merchantRow.locator('td').nth(5).getByRole('combobox').selectOption('exact');
  await dialog.getByRole('button', { name: 'Continue' }).click();

  await expect(steps.getByRole('button', { name: /4 Reconcile/ })).toHaveClass(/active/);
  const reconciliation = dialog.locator('.import-table-wrap table tbody tr', { hasText: 'clearspend-browser-e2e-statement.xlsx' });
  await expect(reconciliation).toContainText('₪300.00');
  await expect(reconciliation).toContainText('Matched');
  await dialog.getByRole('button', { name: 'Continue' }).click();

  await expect(steps.getByRole('button', { name: /5 Approve/ })).toHaveClass(/active/);
  await expect(dialog.locator('.import-preview tbody tr', { hasText: 'Synthetic Browser Import' })).toContainText('Utilities');
  await expect(dialog.getByText('Nothing has been added yet. Approve & import atomically saves the reviewed statement or rolls it all back.')).toBeVisible();
  await dialog.getByRole('button', { name: 'Approve & import' }).click();
  await expect(dialog).toBeHidden();

  const transactions = await page.request.get('/api/transactions?period=all&month=&card=all&q=synthetic%20browser%20import&category=&event_scope=all');
  expect(transactions.ok()).toBeTruthy();
  const transactionPayload = await transactions.json();
  expect(transactionPayload.transactions).toHaveLength(1);
  expect(transactionPayload.transactions[0]).toMatchObject({
    merchant_raw: 'Synthetic Browser Import',
    category: 'Utilities',
    card_last4: '0003',
    billing_month: '2030-12',
  });

  const audit = await page.request.get('/api/mapping');
  expect(audit.ok()).toBeTruthy();
  const auditPayload = await audit.json();
  expect(auditPayload.recent_imports[0]).toMatchObject({
    original_name: 'clearspend-browser-e2e-statement.xlsx',
    inserted_rows: 1,
    duplicate_rows: 0,
  });
});
