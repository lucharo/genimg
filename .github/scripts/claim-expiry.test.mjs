// Tests for claim-expiry.mjs: node --test .github/scripts/claim-expiry.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { parseClaim, leaseEnd, run } from "./claim-expiry.mjs";

const at = (s) => new Date(s);

test("parseClaim reads the until in the claim formats people write", () => {
	assert.equal(parseClaim("looks good"), null);
	assert.deepEqual(parseClaim("taken by session fixer"), { until: null });
	const want = "2026-12-10T22:00:00.000Z";
	for (const body of [
		"taken by session fixer (01a2b3c4) until 2026-12-10T22:00:00Z",
		"Taken by session fixer (01a2b3c4) until 2026-12-10T22:00Z.",
		"taken by session fixer until `2026-12-10T22:00:00Z`",
		"taken by session fixer until 2026-12-10 22:00 UTC",
		"taken by session fixer until 2026-12-10T23:00:00+01:00",
		"taken by session fixer until 2026-12-10T23:00+0100",
	]) assert.equal(parseClaim(body).until?.toISOString(), want, body);
	assert.deepEqual(parseClaim("taken by session fixer until tomorrow"), { until: null });
});

test("leaseEnd: the newest claim's until, else its time plus the lease", () => {
	const claims = [
		{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-01T06:00:00Z" },
		{ at: at("2026-12-02T00:00:00Z"), body: "taken by session b until 2026-12-02T03:00:00Z" },
	];
	assert.equal(leaseEnd({ claims }).toISOString(), "2026-12-02T03:00:00.000Z");
	assert.equal(leaseEnd({ claims: [{ at: at("2026-12-02T00:00:00Z"), body: "taken by session c" }] }).toISOString(),
		"2026-12-03T00:00:00.000Z");
	assert.equal(leaseEnd({ claims: [{ at: at("2026-12-02T00:00:00Z"), body: "taken by session c" }], leaseHours: 2 })
		.toISOString(), "2026-12-02T02:00:00.000Z");
});

test("leaseEnd: a label alone gets the lease from when it was added; a label put back after the claim ran out restarts it", () => {
	assert.equal(leaseEnd({ labeledAt: at("2026-12-02T10:00:00Z") }).toISOString(), "2026-12-03T10:00:00.000Z");
	assert.equal(leaseEnd({}), null);
	const claims = [{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-01T06:00:00Z" }];
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-12-05T00:00:00Z") }).toISOString(), "2026-12-06T00:00:00.000Z");
	// the label added seconds after a short claim does not stretch it
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-12-01T00:00:05Z") }).toISOString(), "2026-12-01T06:00:00.000Z");
	// a claim comment written after the label is the claim, even with a time already past
	assert.equal(leaseEnd({ claims, labeledAt: at("2026-11-30T23:59:00Z") }).toISOString(), "2026-12-01T06:00:00.000Z");
	assert.equal(leaseEnd({ claims: [{ at: at("2026-12-05T00:00:01Z"), body: "taken by session a until 2026-12-01T06:00:00Z" }],
		labeledAt: at("2026-12-05T00:00:00Z") }).toISOString(), "2026-12-01T06:00:00.000Z");
});

test("leaseEnd: a push to a linked pull request after the claim renews the lease; one before it does not", () => {
	const claims = [{ at: at("2026-12-01T00:00:00Z"), body: "taken by session a until 2026-12-01T06:00:00Z" }];
	assert.equal(leaseEnd({ claims, pushes: [at("2026-12-01T20:00:00Z")] }).toISOString(), "2026-12-02T20:00:00.000Z");
	assert.equal(leaseEnd({ claims, pushes: [at("2026-11-30T23:00:00Z")] }).toISOString(), "2026-12-01T06:00:00.000Z");
});

/** A fake GitHub REST API: routes is { "GET /path": body | (body) => response }, writes are recorded. */
function fakeApi(routes) {
	const calls = [];
	const fetchImpl = async (url, init) => {
		const path = url.replace("https://api.github.com", "").replace(/[?&]per_page=100&page=1$/, "");
		const key = `${init.method} ${path}`;
		calls.push({ key, body: init.body ? JSON.parse(init.body) : undefined });
		if (/[?&]page=[2-9]/.test(url)) return { ok: true, status: 200, json: async () => [] };
		const r = routes[key];
		if (r === undefined) return { ok: false, status: 404, json: async () => ({}) };
		if (r instanceof Error) return { ok: false, status: 500, json: async () => ({}) };
		return { ok: true, status: 200, json: async () => (typeof r === "function" ? r() : r) };
	};
	return { calls, fetchImpl };
}

const R = "o/r";
const comment = (created_at, body) => ({ event: "commented", created_at, body });
const labeled = (created_at) => ({ event: "labeled", created_at, label: { name: "claimed" } });
const xref = (number, full = R) => ({ event: "cross-referenced", source: { issue: { number, pull_request: {}, repository: { full_name: full } } } });

test("run frees a lapsed claim, keeps a live one and one renewed by a push, and ignores pull requests", async () => {
	const { calls, fetchImpl } = fakeApi({
		[`GET /repos/${R}/issues?state=open&labels=claimed`]: [{ number: 1 }, { number: 2 }, { number: 3 }, { number: 9, pull_request: {} }],
		[`GET /repos/${R}/issues/1/timeline`]: [labeled("2026-12-01T00:00:00Z"), comment("2026-12-01T00:00:01Z", "taken by session a (01a2b3c4) until 2026-12-01T06:00:00Z")],
		[`GET /repos/${R}/issues/2/timeline`]: [labeled("2026-12-02T00:00:00Z"), comment("2026-12-02T00:00:01Z", "taken by session b until 2026-12-03T00:00:00Z")],
		[`GET /repos/${R}/issues/3/timeline`]: [comment("2026-12-01T00:00:00Z", "taken by session c until 2026-12-01T06:00:00Z"), xref(40), xref(41, "o/other")],
		[`GET /repos/${R}/pulls/40`]: { head: { sha: "abc" } },
		[`GET /repos/${R}/commits/abc`]: { commit: { committer: { date: "2026-12-02T01:00:00Z" } } },
		[`DELETE /repos/${R}/issues/1/labels/claimed`]: [],
		[`POST /repos/${R}/issues/1/comments`]: {},
	});
	const lines = [];
	const r = await run({ repo: R, token: "t", now: at("2026-12-02T12:00:00Z"), fetchImpl, log: (l) => lines.push(l) });
	assert.deepEqual(r, { freed: [1], live: [2, 3], errors: [] });
	const writes = calls.filter((c) => !c.key.startsWith("GET"));
	assert.deepEqual(writes.map((c) => c.key), [`DELETE /repos/${R}/issues/1/labels/claimed`, `POST /repos/${R}/issues/1/comments`]);
	assert.match(writes[1].body.body, /^claim expired; free to pick up \(the lease ended 2026-12-01T06:00:00Z\)\.$/);
	assert.ok(lines.some((l) => l.startsWith("#3: skipped o/other#41")), lines.join("\n"));
	assert.ok(!calls.some((c) => c.key.includes("/issues/9/")));
});

test("run in dry-run mode writes nothing", async () => {
	const { calls, fetchImpl } = fakeApi({
		[`GET /repos/${R}/issues?state=open&labels=claimed`]: [{ number: 1 }],
		[`GET /repos/${R}/issues/1/timeline`]: [comment("2026-12-01T00:00:00Z", "taken by session a until 2026-12-01T06:00:00Z")],
	});
	const r = await run({ repo: R, token: "t", dryRun: true, now: at("2026-12-02T00:00:00Z"), fetchImpl, log: () => {} });
	assert.deepEqual(r.freed, [1]);
	assert.ok(calls.every((c) => c.key.startsWith("GET")));
});

test("run keeps the claim when a read fails, including a same-repo linked pull request", async () => {
	const { calls, fetchImpl } = fakeApi({
		[`GET /repos/${R}/issues?state=open&labels=claimed`]: [{ number: 1 }, { number: 2 }],
		[`GET /repos/${R}/issues/1/timeline`]: new Error("boom"),
		[`GET /repos/${R}/issues/2/timeline`]: [comment("2026-12-01T00:00:00Z", "taken by session a until 2026-12-01T06:00:00Z"), xref(40)],
		[`GET /repos/${R}/pulls/40`]: new Error("boom"),
	});
	const r = await run({ repo: R, token: "t", now: at("2026-12-09T00:00:00Z"), fetchImpl, log: () => {} });
	assert.deepEqual(r, { freed: [], live: [], errors: [1, 2] });
	assert.ok(calls.every((c) => c.key.startsWith("GET")));
});
