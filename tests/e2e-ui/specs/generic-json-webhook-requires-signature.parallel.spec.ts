import { createHash, createHmac, randomUUID } from 'node:crypto';
import { expect, test } from '@playwright/test';

import { AstraApi } from '../fixtures/astraApi';
import { channelCallback } from '../fixtures/channelCallback';
import { absoluteApiUrl, apiPath, appPath } from '../fixtures/env';
import { PlatformApi, type DeploymentRecord } from '../fixtures/platformApi';

test('a Generic JSON webhook persists and enforces its signed requests setting', async ({ page, request }) => {
  const astra = new AstraApi(request);
  const platform = new PlatformApi(request);
  const nonce = randomUUID();
  const agent = await astra.defaultAgent();
  const actor = await astra.data<{ user_id: string }>('GET', '/user/current');
  const recipient = await channelCallback();
  const collection = `/admin/agents/${agent.agent_id}/deployments`;
  let binding: DeploymentRecord | undefined;
  let sessionId: string | undefined;
  let passed = false;
  try {
    await page.goto(appPath('/manage/deployments/new'));
    await page.getByLabel('Agent or Assistant', { exact: true }).selectOption(`agent:${agent.agent_id}`);
    await page.getByLabel('Trigger', { exact: true }).selectOption('channel:generic_json');
    await page.getByLabel('Run messages as', { exact: true }).selectOption('account');
    await page.getByLabel('Execution account user ID', { exact: true }).fill(actor.user_id);
    const requireSignature = page.getByRole('switch', { name: 'Require signed requests' });
    await requireSignature.click();
    await expect(requireSignature).toBeChecked();
    const creating = page.waitForResponse((response) =>
      new URL(response.url()).pathname === apiPath(collection) && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Create', exact: true }).click();
    const created = await creating;
    expect(created.ok(), created.ok() ? undefined : await created.text()).toBe(true);
    const record: DeploymentRecord = (await created.json()).data;
    binding = record;
    const secret = record.secret;
    expect(secret).toBeTruthy();
    const readConfig = async () => (await platform.listDeployments(agent.agent_id))
      .find(({ deployment_id }) => deployment_id === record.deployment_id)?.channel_config;
    expect(await readConfig()).toEqual({ signed_requests: true });

    for (const config of [{}, { signed_requests: false }, { signed_requests: true }]) {
      await platform.updateDeployment(agent.agent_id, record.deployment_id, { channel_config: config });
      expect(await readConfig()).toEqual(config);
    }
    for (const [config, message] of [
      [{ signed_requests: 'true' }, 'channel_config.signed_requests must be a boolean'],
      [{ unknown: true }, 'channel_config has unsupported fields: unknown'],
    ] as const) {
      const refused = await request.put(apiPath(`${collection}/${record.deployment_id}`), {
        data: { channel_config: config },
      });
      expect(refused.status()).toBe(400);
      expect(await refused.json()).toMatchObject({ code: 'CHANNEL_CONFIG_INVALID', message });
    }
    expect(await readConfig()).toEqual({ signed_requests: true });

    const trigger = absoluteApiUrl(`/deployments/${record.deployment_id}/trigger`);
    const body = JSON.stringify({
      text: 'Reply with the word fixture.',
      message_id: nonce,
      conversation_id: nonce,
      reply: { callback_url: recipient.url },
    });
    const post = (headers: Record<string, string>) => fetch(trigger, {
      method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body,
    });
    const unsigned = await post({ 'X-Channel-Secret': secret! });
    expect(unsigned.status).toBe(401);
    expect(await unsigned.json()).toMatchObject({ code: 'CHANNEL_UNAUTHORIZED' });

    const timestamp = String(Math.floor(Date.now() / 1000));
    const digest = createHash('sha256').update(body).digest('hex');
    const signature = createHmac('sha256', secret!).update(`${timestamp}.${digest}`).digest('base64');
    const signedHeaders = { 'X-Webhook-Timestamp': timestamp, 'X-Webhook-Signature': signature };
    const signed = await post(signedHeaders);
    expect(signed.ok, signed.ok ? undefined : await signed.text()).toBe(true);
    const ack = (await signed.json()).data;
    expect(ack).toMatchObject({ status: 'accepted', session_id: expect.any(String) });
    sessionId = ack.session_id;
    await expect.poll(() => recipient.deliveries, { timeout: 90_000 })
      .toEqual([expect.objectContaining({ text: expect.stringContaining('fixture'), messageId: expect.any(String) })]);
    expect(recipient.errors).toEqual([]);

    await expect.poll(async () => {
      const duplicate = await post(signedHeaders);
      expect(duplicate.ok, duplicate.ok ? undefined : await duplicate.text()).toBe(true);
      return (await duplicate.json()).data;
    }).toMatchObject({ status: 'duplicate', session_id: sessionId });
    const history = await astra.getMessages(ack.session_id);
    expect(history.messages.filter((message) => message.role === 'user')).toHaveLength(1);
    expect(recipient.deliveries).toHaveLength(1);
    passed = true;
  } finally {
    await recipient.close();
    if (passed) {
      if (sessionId) await astra.deleteSession(sessionId);
      if (binding) await platform.deleteDeployment(agent.agent_id, binding.deployment_id);
    }
  }
});
