#!/usr/bin/env node
// claim-expiry: frees GitHub issues whose claim has lapsed, so someone else can pick them up.
//
// A claim is the `claimed` label plus a comment:
//   taken by session <name> (<id>) until <ISO-8601 UTC time>
// The newest such comment sets the lease, and editing its "until" moves it. Any push to a pull request linked to the
// issue renews the lease to that push plus CLAIM_LEASE_HOURS. A claim comment without an "until", or a label with no
// claim comment, gets CLAIM_LEASE_HOURS from when it was made. Once the lease has passed, this removes the label and
// comments "claim expired; free to pick up". Releasing a claim early is removing the label by hand, with a comment.
//
// The same file sits in every repository that uses claims: change them all together.
//
// Environment: GITHUB_TOKEN, GITHUB_REPOSITORY (owner/repo), CLAIM_LABEL (default "claimed"), CLAIM_LEASE_HOURS
// (default 24), DRY_RUN=1 to report without changing anything, GITHUB_API_URL. REST only, no GraphQL.
import { pathToFileURL } from "node:url";
import { appendFileSync } from "node:fs";

const HOUR = 3600_000;
const CLAIM = /\btaken by\b/i;
const UNTIL = /\buntil\s+`?(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)\s*(Z|UTC|[+-]\d{2}:?\d{2})`?/i;

/** The claim a comment makes: null when it makes none, else { until } (a Date, or null when it names no time). */
export function parseClaim(body) {
	if (!CLAIM.test(body ?? "")) return null;
	const m = String(body).match(UNTIL);
	if (!m) return { until: null };
	const zone = /^(z|utc)$/i.test(m[3]) ? "Z" : m[3].replace(/^([+-]\d{2})(\d{2})$/, "$1:$2");
	const t = Date.parse(`${m[1]}T${m[2]}${zone}`);
	return { until: Number.isFinite(t) ? new Date(t) : null };
}

/**
 * When a claim's lease ends, or null when nothing says when it began.
 * claims: [{ at: Date, body }] (claim comments, any order); labeledAt: the label's newest `labeled` event (Date|null);
 * pushes: Dates of pushes to linked pull requests.
 */
export function leaseEnd({ claims = [], labeledAt = null, pushes = [], leaseHours = 24 }) {
	const lease = leaseHours * HOUR;
	const newest = [...claims].sort((a, b) => b.at - a.at)[0];
	let start = null;
	let end = null;
	if (newest) {
		start = newest.at;
		end = parseClaim(newest.body)?.until ?? new Date(newest.at.getTime() + lease);
	}
	if (labeledAt && (!newest || (labeledAt > newest.at && labeledAt > end))) {
		// no claim comment, or the label was put back after the last claim had run out
		start = labeledAt;
		end = new Date(labeledAt.getTime() + lease);
	}
	if (!end) return null;
	for (const p of pushes) if (p >= start && p.getTime() + lease > end.getTime()) end = new Date(p.getTime() + lease);
	return end;
}

function api({ token, apiUrl, fetchImpl }) {
	return async (method, path, body) => {
		const res = await fetchImpl(`${apiUrl}${path}`, {
			method,
			headers: {
				accept: "application/vnd.github+json",
				authorization: `Bearer ${token}`,
				"x-github-api-version": "2022-11-28",
				...(body ? { "content-type": "application/json" } : {}),
			},
			body: body ? JSON.stringify(body) : undefined,
		});
		if (!res.ok) throw new Error(`${method} ${path}: HTTP ${res.status}`);
		return res.status === 204 ? null : res.json();
	};
}

async function pages(call, path) {
	const out = [];
	for (let page = 1; ; page++) {
		const batch = await call("GET", `${path}${path.includes("?") ? "&" : "?"}per_page=100&page=${page}`);
		out.push(...batch);
		if (batch.length < 100) return out;
	}
}

/** Frees the lapsed claims in one repository. Returns { freed, live, errors } (issue numbers). */
export async function run({
	repo, token, label = "claimed", leaseHours = 24, dryRun = false, now = new Date(),
	apiUrl = "https://api.github.com", fetchImpl = fetch, log = console.log,
}) {
	const call = api({ token, apiUrl, fetchImpl });
	const result = { freed: [], live: [], errors: [] };
	const issues = (await pages(call, `/repos/${repo}/issues?state=open&labels=${encodeURIComponent(label)}`))
		.filter((i) => !i.pull_request);
	for (const issue of issues) {
		const n = issue.number;
		try {
			const timeline = await pages(call, `/repos/${repo}/issues/${n}/timeline`);
			const claims = timeline
				.filter((e) => e.event === "commented" && parseClaim(e.body))
				.map((e) => ({ at: new Date(e.created_at), body: e.body }));
			const labeled = timeline.filter((e) => e.event === "labeled" && e.label?.name === label).map((e) => new Date(e.created_at));
			const labeledAt = labeled.length ? new Date(Math.max(...labeled)) : null;
			const pushes = [];
			const linked = new Set();
			for (const e of timeline) {
				const src = e.event === "cross-referenced" ? e.source?.issue : null;
				const full = src?.repository?.full_name;
				if (!src?.pull_request || !full) continue;
				const key = `${full}#${src.number}`;
				if (linked.has(key)) continue;
				linked.add(key);
				try {
					const pr = await call("GET", `/repos/${full}/pulls/${src.number}`);
					const commit = await call("GET", `/repos/${full}/commits/${pr.head.sha}`);
					pushes.push(new Date(commit.commit.committer.date));
				} catch (err) {
					// a pull request in another repository this token cannot read says nothing either way
					if (full.toLowerCase() === repo.toLowerCase()) throw err;
					log(`#${n}: skipped ${key} (${err.message})`);
				}
			}
			const end = leaseEnd({ claims, labeledAt, pushes, leaseHours });
			if (!end) {
				log(`#${n}: no claim comment or label event found; left alone`);
				result.live.push(n);
				continue;
			}
			if (end > now) {
				log(`#${n}: claimed until ${end.toISOString()}`);
				result.live.push(n);
				continue;
			}
			const note = `claim expired; free to pick up (the lease ended ${end.toISOString().replace(/\.\d+Z$/, "Z")}).`;
			if (dryRun) {
				log(`#${n}: would free (lease ended ${end.toISOString()})`);
			} else {
				await call("DELETE", `/repos/${repo}/issues/${n}/labels/${encodeURIComponent(label)}`);
				await call("POST", `/repos/${repo}/issues/${n}/comments`, { body: note });
				log(`#${n}: freed (lease ended ${end.toISOString()})`);
			}
			result.freed.push(n);
		} catch (err) {
			// a failed read is not a reading: keep the claim and say so
			log(`#${n}: error, left alone: ${err.message}`);
			result.errors.push(n);
		}
	}
	return result;
}

async function main() {
	const env = process.env;
	if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY) {
		console.error("claim-expiry: GITHUB_TOKEN and GITHUB_REPOSITORY are required");
		process.exit(2);
	}
	const leaseHours = Number(env.CLAIM_LEASE_HOURS || 24);
	if (!(leaseHours > 0)) {
		console.error(`claim-expiry: CLAIM_LEASE_HOURS must be a positive number, not ${env.CLAIM_LEASE_HOURS}`);
		process.exit(2);
	}
	const r = await run({
		repo: env.GITHUB_REPOSITORY, token: env.GITHUB_TOKEN, label: env.CLAIM_LABEL || "claimed", leaseHours,
		dryRun: env.DRY_RUN === "1" || env.DRY_RUN === "true", apiUrl: env.GITHUB_API_URL || "https://api.github.com",
	});
	const line = `${env.DRY_RUN ? "Dry run: " : ""}${r.freed.length} freed, ${r.live.length} still claimed, ${r.errors.length} errors`;
	console.log(line);
	if (env.GITHUB_STEP_SUMMARY) appendFileSync(env.GITHUB_STEP_SUMMARY, `${line}\n`);
	if (r.errors.length) process.exit(1);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main();
