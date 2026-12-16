import { randomUUID } from 'node:crypto';

import { expect, test } from '@playwright/test';

import { AstraApi } from '../fixtures/astraApi';
import { apiPath, appPath, parseTimeoutEnv } from '../fixtures/env';
import { PlatformApi } from '../fixtures/platformApi';
import { onPassOnly, trackSessions } from '../fixtures/sessionCleanup';

// The issuance screen and the sender both hold a live credential.
test.use({ trace: 'off', screenshot: 'off', video: 'off' });

const sessions = trackSessions();
let agentId = '';
onPassOnly(async ({ request }) => {
  if (agentId) await new AstraApi(request).deleteAgent(agentId);
});

async function waitingBox(platform: PlatformApi, previous = ''): Promise<string> {
  let box = '';
  await expect.poll(async () => {
    const status = await platform.preparedRuntime(agentId);
    if (status.last_error) throw new Error(String(status.last_error));
    box = String(status.sandbox_id || '');
    return status.ready && Number(status.prepared_count) > 0 && box && box !== previous;
  }, { timeout: parseTimeoutEnv('ASTRABOX_E2E_AGENT_POOL_TIMEOUT_MS', 60_000) }).toBe(true);
  return box;
}

test('an external POST replaces only waiting capacity and preserves the conversation', async ({ page, request }) => {
  const api = new AstraApi(request);
  const platform = new PlatformApi(request);
  const profile = String(process.env.ASTRABOX_E2E_PREWARM_CONVERSATION_ENVIRONMENT || '').trim();
  expect(profile).not.toBe('');
  const reference = await api.defaultAgent(process.env.ASTRABOX_E2E_RESEARCH_AGENT);
  const agent = await api.createAgent({
    name: 'Webhook ' + randomUUID(), runtime_profile_name: profile,
    model: reference.model, prepared_capacity: 1,
  });
  agentId = agent.agent_id;
  expect(agent.version).toEqual(expect.any(Number));
  const claim = async (box: string) => {
    const { session_id: sid } = await api.startConversation(agentId);
    sessions.push(sid);
    expect((await api.waitForSessionReady(sid)).sandbox_id).toBe(box);
    return sid;
  };
  await page.goto(appPath('/manage/agents/' + agentId));
  await page.getByRole('button', { name: 'Automatic prewarming' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Webhook name').fill('CI');
  await dialog.getByRole('button', { name: 'Create', exact: true }).click();
  const address = new URL(await dialog.getByLabel('Callback URL', { exact: true }).inputValue());
  expect(address.origin).toBe(new URL(page.url()).origin);
  expect(address.pathname.startsWith(apiPath('/prewarm-webhooks/'))).toBe(true);
  const credential = dialog.getByLabel('Secret', { exact: true });
  const secret = await credential.inputValue();
  await dialog.getByRole('button', { name: 'I saved the secret' }).click();
  await expect(credential).toHaveCount(0);
  await expect(dialog.getByText('No prewarm requests received yet')).toBeVisible();

  const originalBox = await waitingBox(platform);
  const original = await claim(originalBox);
  const folder = String((await api.adminSessionDetail(original)).runtime_identity?.workspace_dir || '');
  expect(folder).not.toBe('');
  const marker = randomUUID();
  await api.uploadFileText(original, folder, 'marker.txt', marker);
  const waiting = await waitingBox(platform, originalBox);

  // A sender has no console cookie or platform login. No source or event is required.
  const delivery = randomUUID();
  const send = () => fetch(address, {
    method: 'POST', headers: { 'X-Webhook-Secret': secret, 'Idempotency-Key': delivery },
    redirect: 'error',
  });
  for (const status of ['accepted', 'duplicate']) {
    const receipt = await send();
    expect(receipt.status).toBe(202);
    expect((await receipt.json()).data.status).toBe(status);
  }
  await dialog.getByRole('button', { name: 'Refresh' }).click();
  await expect(dialog.getByText(/^Last prewarm request received/)).toBeVisible();
  const replacement = await waitingBox(platform, waiting);
  expect(replacement).not.toBe(originalBox);
  await claim(replacement);
  expect((await api.getSession(original)).sandbox_id).toBe(originalBox);
  expect(await api.downloadFileText(original, folder + '/marker.txt')).toBe(marker);
  expect((await api.getAgent(agentId)).version).toBe(agent.version);

  await dialog.getByRole('button', { name: 'Delete' }).click();
  await page.getByRole('alertdialog').getByRole('button', { name: 'Delete' }).click();
  await expect(dialog.getByText('CI', { exact: true })).toHaveCount(0);
  expect((await send()).status).toBe(401);
});
