import { expect, test } from "@playwright/test";
import { settle, stubApi } from "./layoutHelpers";

const CONVERSATION_VIEWPORTS = [
  { name: "narrow", width: 768, height: 1024 },
  { name: "desktop", width: 1440, height: 900 },
] as const;

const LONG_URL =
  "https://project.alipay.com/workItem/extremely_long_unbroken_path_segment_for_layout_regression_check_0123456789abcdef";

const LONG_JSON_PRE = [
  "```json",
  JSON.stringify({ detailUrl: LONG_URL, event: "webhook_delivery", status: "ok" }, null, 2),
  "```",
].join("\n");

const WIDE_TABLE = [
  "| ColumnOne | ColumnTwo | ColumnThree | ColumnFour | ColumnFive | ColumnSix |",
  "| --- | --- | --- | --- | --- | --- |",
  "| alpha_value_01 | beta_value_02 | gamma_value_03 | delta_value_04 | epsilon_value_05 | zeta_value_06 |",
].join("\n");

for (const vp of CONVERSATION_VIEWPORTS) {
  test.describe(`conversation layout geometry @ ${vp.name} (${vp.width}x${vp.height})`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test("header title, failed-input ordering, user bubble overflow, and composer attachments", async ({
      page,
    }) => {
      await stubApi(page);

      await page.route("**/api/v1/sessions/s-004", async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            code: "OK",
            message: "ok",
            data: {
              session_id: "s-004",
              user_id: "u-1",
              title: "bi-submit",
              state: "READY",
              permission_mode: "default",
              model_name: "claude-opus-5",
              agent_id: "ag-001",
              agent_name: "Release Notes Writer",
              engine_kind: "claude_code",
              engine_capabilities: {
                input_content_types: ["text", "image", "document"],
                input_content_limits: {
                  image: { media_types: ["image/png"], max_bytes: 5 * 1024 * 1024 },
                  document: {
                    media_types: ["application/pdf", "text/plain"],
                    max_bytes: 24 * 1024 * 1024,
                  },
                },
              },
              created_at: "2026-12-08T15:17:00.000Z",
              updated_at: "2026-12-08T15:23:30.000Z",
            },
          }),
        });
      });

      const messages = [
        {
          id: "cm-failed-early",
          role: "user",
          parts: [{ type: "text", text: "Earlier channel message needing authorization" }],
          metadata: {
            input_id: "in-failed-early",
            conversation_order: null,
            created_at: "2026-12-08T15:17:45.328Z",
            state: "failed",
            source: "channel",
            failure: {
              code: "TURN_PREPARATION_USER_ACTION_REQUIRED",
              message: "Please authorize this Agent first.",
            },
          },
        },
        {
          id: "cm-admitted-late",
          role: "user",
          parts: [{ type: "text", text: `${LONG_URL}\n\n${LONG_JSON_PRE}\n\n${WIDE_TABLE}` }],
          metadata: {
            input_id: "in-admitted-late",
            conversation_order: 4,
            created_at: "2026-12-08T15:23:19.378Z",
            state: "admitted",
            source: "console",
          },
        },
        {
          id: "resp-latest",
          role: "assistant",
          parts: [{ type: "text", text: "Processed the webhook payload.", state: "done" }],
          metadata: {
            response_id: "resp-latest",
            conversation_order: 6,
            input_ids: ["in-admitted-late"],
            origin: "input",
            status: "ended",
            outcome: "completed",
            started_at: "2026-12-08T15:23:20.000Z",
            ended_at: "2026-12-08T15:23:25.000Z",
          },
        },
      ];

      await page.route("**/api/v1/sessions/s-004/history-blocks**", async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            code: "OK",
            message: "ok",
            data: {
              messages,
              has_more: false,
              next_cursor: null,
              paging_mode: "blocks",
              block_count: messages.length,
              output_seq: 12,
              pending_interaction: null,
            },
          }),
        });
      });

      await page.goto("/sessions/s-004", { waitUntil: "domcontentloaded" });
      await settle(page);

      // 1. Short header title must never truncate while header space remains.
      const titleMetrics = await page
        .locator('[data-slot="inline-editable-title"] button')
        .evaluate((el) => ({
          text: el.textContent?.trim() ?? "",
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
        }));
      expect(titleMetrics.text).toBe("bi-submit");
      expect(titleMetrics.scrollWidth).toBeLessThanOrEqual(titleMetrics.clientWidth);

      // 2. Earlier failed input appears before the later admitted input and converges to settled status.
      const rowOrder = await page
        .locator("[data-message-id]")
        .evaluateAll((els) => els.map((el) => el.getAttribute("data-message-id")));
      expect(rowOrder).toEqual(["cm-failed-early", "cm-admitted-late", "resp-latest"]);

      const earlyRow = page.locator('[data-message-id="cm-failed-early"]');
      await expect(earlyRow.getByTestId("user-message-failure-settled")).toBeVisible();
      await expect(earlyRow.getByTestId("user-message-failure")).toHaveCount(0);

      // 3. Long URLs, long <pre> blocks, and wide tables stay inside the user bubble and scroll cleanly.
      const lateBubble = page.locator('[data-message-id="cm-admitted-late"] [data-slot="conversation-bubble-body"]');
      const bubbleGeometry = await lateBubble.evaluate((el) => {
        const bubbleRect = el.getBoundingClientRect();
        const prose = el.querySelector('[data-slot="markdown-prose"]')?.getBoundingClientRect();
        const pre = el.querySelector("pre");
        const preRect = pre?.getBoundingClientRect();
        const preStyle = pre ? getComputedStyle(pre) : null;
        const tableWrap = el.querySelector('[data-slot="markdown-table-scroll"]');
        const tableRect = tableWrap?.getBoundingClientRect();
        const tableStyle = tableWrap ? getComputedStyle(tableWrap) : null;
        return {
          bubbleRight: bubbleRect.right,
          proseRight: prose?.right ?? 0,
          preRight: preRect?.right ?? 0,
          preOverflowX: preStyle?.overflowX ?? "",
          tableRight: tableRect?.right ?? 0,
          tableOverflowX: tableStyle?.overflowX ?? "",
        };
      });
      expect(bubbleGeometry.proseRight).toBeLessThanOrEqual(bubbleGeometry.bubbleRight + 1);
      expect(bubbleGeometry.preRight).toBeLessThanOrEqual(bubbleGeometry.bubbleRight + 1);
      expect(["auto", "scroll"]).toContain(bubbleGeometry.preOverflowX);
      expect(bubbleGeometry.tableRight).toBeLessThanOrEqual(bubbleGeometry.bubbleRight + 1);
      expect(["auto", "scroll"]).toContain(bubbleGeometry.tableOverflowX);

      // 4. Staged attachments in composer align flush-left with a single chip border.
      await page.getByTestId("composer-file-input").setInputFiles({
        name: "webhook-report.md",
        mimeType: "text/markdown",
        buffer: Buffer.from("# Webhook report\n"),
      });
      const strip = page.getByTestId("composer-attachments-strip");
      await expect(strip).toBeVisible();
      const align = await strip.evaluate((el) => {
        const chip = el.querySelector('[data-slot="attachment-chip"]');
        const stripRect = el.getBoundingClientRect();
        const chipRect = chip!.getBoundingClientRect();
        return {
          deltaLeft: chipRect.left - stripRect.left,
        };
      });
      expect(align.deltaLeft).toBeGreaterThanOrEqual(0);
      expect(align.deltaLeft).toBeLessThan(24);
    });
  });
}
