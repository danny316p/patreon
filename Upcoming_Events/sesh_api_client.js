"use strict";

const TIME_ZONE = "America/New_York";
const API_URL = "https://sesh.fyi/api/v1";

function formatLocalDateTime(event) {
  const { year, month, day } = event.date;
  const hour = Math.floor(event.minutes / 60);
  const minute = event.minutes % 60;
  return [
    `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`,
    `T${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}:00`,
  ].join("");
}

function localDateTimeFromIso(value) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: TIME_ZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(value));
  const fields = Object.fromEntries(parts.map(({ type, value: part }) => [type, part]));
  return `${fields.year}-${fields.month}-${fields.day}T${fields.hour}:${fields.minute}:00`;
}

function eventKey(event) {
  return `${event.name}\n${localDateTimeFromIso(event.start_time)}`;
}

function dateBoundary(date, endOfDay) {
  const day = `${String(date.year).padStart(4, "0")}-${String(date.month).padStart(2, "0")}-${String(date.day).padStart(2, "0")}`;
  return `${day}T${endOfDay ? "23:59:59" : "00:00:00"}Z`;
}

class SeshApiClient {
  constructor({ token, guildId, channelId, fetcher = fetch, delay = sleep }) {
    if (!token || !guildId || !channelId) {
      throw new Error("Sesh API token, guild ID, and channel ID are required.");
    }
    const tokenGuildId = token.match(/^sesh_g(\d+)_/)?.[1];
    if (!tokenGuildId || tokenGuildId !== guildId) {
      throw new Error("The Sesh API token must belong to the configured Discord server.");
    }
    if (!/^\d+$/.test(channelId)) {
      throw new Error("SESH_CHANNEL_ID must be a Discord channel ID.");
    }
    this.token = token;
    this.guildId = guildId;
    this.channelId = channelId;
    this.fetcher = fetcher;
    this.delay = delay;
  }

  async request(url, init = {}) {
    const response = await this.fetcher(url, {
      ...init,
      headers: {
        Authorization: `Bearer ${this.token}`,
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
      },
    });
    if (!response.ok) {
      let message = "";
      try {
        const payload = await response.json();
        message = payload.error?.message ?? payload.message ?? "";
      } catch {
        message = "";
      }
      throw new Error(
        `Sesh API returned HTTP ${response.status}${message ? `: ${message}` : ""}.`,
      );
    }
    return response.json();
  }

  async listEvents(events) {
    const sorted = [...events].sort((left, right) =>
      formatLocalDateTime(left).localeCompare(formatLocalDateTime(right)),
    );
    const firstDate = sorted[0].date;
    const lastDate = sorted[sorted.length - 1].date;
    const allEvents = [];
    let offset = 0;
    let hasMore;
    do {
      const params = new URLSearchParams({
        limit: "100",
        offset: String(offset),
        start_after: dateBoundary(firstDate, false),
        start_before: dateBoundary(lastDate, true),
      });
      const response = await this.request(`${API_URL}/events?${params}`);
      allEvents.push(...response.data);
      hasMore = response.pagination.has_more;
      offset += response.pagination.limit;
    } while (hasMore);
    return allEvents;
  }

  async getExistingEvents(events) {
    const existing = await this.listEvents(events);
    const existingKeys = new Set(existing.map(eventKey));
    return events.filter((event) =>
      existingKeys.has(`${event.title}\n${formatLocalDateTime(event)}`),
    );
  }

  async createEvent(event) {
    const payload = {
      name: event.title,
      start_time: formatLocalDateTime(event),
      timezone: TIME_ZONE,
      channel_id: this.channelId,
      ...(event.durationMinutes
        ? { duration: event.durationMinutes * 60 * 1000 }
        : {}),
      ...(event.description ? { description: event.description } : {}),
      ...(event.location ? { location: event.location } : {}),
    };
    return this.request(`${API_URL}/events`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async createEvents(events, onProgress = () => {}) {
    const results = [];
    for (let index = 0; index < events.length; index += 1) {
      try {
        await this.createEvent(events[index]);
        results.push({ event: events[index], success: true });
      } catch (error) {
        results.push({ event: events[index], success: false, error });
      }
      onProgress(results[index], index + 1, events.length);
      if (index + 1 < events.length) await this.delay(1000);
    }
    return results;
  }
}

function sleep(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

module.exports = { SeshApiClient, TIME_ZONE, formatLocalDateTime };
