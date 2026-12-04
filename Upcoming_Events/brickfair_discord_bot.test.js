"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { getConfig, readScheduleAttachment } = require("./brickfair_discord_bot.js");

const validConfig = {
  DISCORD_BOT_TOKEN: "discord-token",
  DISCORD_CLIENT_ID: "123",
  DISCORD_GUILD_ID: "456",
  SESH_API_TOKEN: "sesh_g456_token",
  SESH_GUILD_ID: "456",
  SESH_CHANNEL_ID: "789",
};

test("requires matching Discord and Sesh server IDs", () => {
  assert.deepEqual(getConfig(validConfig), {
    discordToken: "discord-token",
    discordClientId: "123",
    discordGuildId: "456",
    seshApiToken: "sesh_g456_token",
    seshGuildId: "456",
    seshChannelId: "789",
  });
  assert.throws(
    () => getConfig({ ...validConfig, SESH_GUILD_ID: "999" }),
    /must match/,
  );
  assert.throws(
    () => getConfig({ ...validConfig, SESH_CHANNEL_ID: undefined }),
    /SESH_CHANNEL_ID/,
  );
});

test("accepts only small plain-text schedule attachments", async () => {
  const contents = "Saturday, November 7, 2026\n8:30 AM: World Of Lights";
  const fetcher = async () => new Response(contents, { status: 200 });
  const text = await readScheduleAttachment(
    { name: "schedule.txt", size: Buffer.byteLength(contents), url: "https://discord.test/file" },
    fetcher,
  );
  assert.equal(text, contents);
  await assert.rejects(
    readScheduleAttachment(
      { name: "schedule.html", size: 10, url: "https://discord.test/file" },
      fetcher,
    ),
    /plain-text/,
  );
  await assert.rejects(
    readScheduleAttachment(
      { name: "schedule.txt", size: 1024 * 1024 + 1, url: "https://discord.test/file" },
      fetcher,
    ),
    /1 MB/,
  );
});
