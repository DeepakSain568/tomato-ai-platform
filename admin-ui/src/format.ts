import type { Policy } from "./types";

const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 });
const numFmt = new Intl.NumberFormat("en-IN");

/** ₹ amounts; tiny non-zero values show 4 decimals so test traffic is visible. */
export function inr(v: number | null | undefined): string {
  const n = Number(v ?? 0);
  if (!Number.isFinite(n)) return "—";
  if (n !== 0 && Math.abs(n) < 0.01) return `₹${n.toFixed(4)}`;
  return inrFmt.format(n);
}

export function num(v: number | null | undefined): string {
  const n = Number(v ?? 0);
  return Number.isFinite(n) ? numFmt.format(n) : "—";
}

export function policyLabel(p: Policy | string): string {
  return p === "best_quality" ? "Best quality" : p === "fastest" ? "Fastest" : p === "cheapest" ? "Cheapest" : p;
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}

export function ms(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v >= 10_000 ? `${(v / 1000).toFixed(1)} s` : v >= 100 ? `${Math.round(v)} ms` : `${v.toFixed(1)} ms`;
}

export function pct(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
  const p = ratio * 100;
  return p === 0 ? "0%" : p < 0.1 ? "<0.1%" : `${p.toFixed(p < 10 ? 1 : 0)}%`;
}

export function ago(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
}

/** Bucket label: time of day for short windows, date for 7d. */
export function bucketLabel(iso: string, bucketSeconds: number): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return bucketSeconds >= 6 * 3600
    ? d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit" })
    : d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
}

export function statusTone(status: string): "ok" | "warn" | "bad" {
  return status === "success" ? "ok" : status === "stream_error" || status === "all_providers_failed" ? "bad" : "warn";
}