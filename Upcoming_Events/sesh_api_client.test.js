"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { SeshApiClient } = require("./sesh_api_client.js");

test("sends parsed event duration to the Sesh API in milliseconds", async () => {
  let request;
  const api = new SeshApiClient({
    token: "sesh_g12345_test-token",
    guildId: "12345",
    channelId: "67890",
    fetcher: async (url, init) => {
      request = { url, init };
      return new Response(JSON.stringify({ id: "event-id" }), { status: 201 });
    },
  });

  await api.createEvent({
    title: "World Of Lights",
    date: { year: 2026, month: 11, day: 6 },
    minutes: 20 * 60 + 30,
    durationMinutes: 90,
  });

  assert.equal(request.url, "https://sesh.fyi/api/v1/events");
  assert.deepEqual(JSON.parse(request.init.body), {
    name: "World Of Lights",
    start_time: "2026-11-06T20:30:00",
    timezone: "America/New_York",
    channel_id: "67890",
    duration: 90 * 60 * 1000,
  });
});

test("checks every page when finding duplicate events", async () => {
  const requests = [];
  const api = new SeshApiClient({
    token: "sesh_g12345_test-token",
    guildId: "12345",
    channelId: "67890",
    fetcher: async (url) => {
      requests.push(new URL(url));
      const secondPage = requests.length === 2;
      return new Response(JSON.stringify({
        data: secondPage
          ? [{
              name: "World Of Lights",
              start_time: "2026-11-06T20:30:00-05:00",
            }]
          : [],
        pagination: {
          limit: 100,
          offset: secondPage ? 100 : 0,
          has_more: !secondPage,
        },
      }), { status: 200 });
    },
  });

  const duplicates = await api.getExistingEvents([{
    title: "World Of Lights",
    date: { year: 2026, month: 11, day: 6 },
    minutes: 20 * 60 + 30,
  }]);

  assert.equal(duplicates.length, 1);
  assert.deepEqual(requests.map((url) => url.searchParams.get("offset")), ["0", "100"]);
});
