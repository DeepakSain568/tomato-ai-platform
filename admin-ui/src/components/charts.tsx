// Dependency-free SVG charts. Width scales with the container (viewBox + preserveAspectRatio="none").
import { bucketLabel } from "../format";

const W = 600;
const H = 140;

export function niceMax(v: number): number {
  if (!Number.isFinite(v) || v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

/** SVG path for a line; null values break the line instead of dropping to zero. */
export function linePath(values: (number | null)[], max: number, w = W, h = H): string {
  if (values.length === 0) return "";
  const step = values.length > 1 ? w / (values.length - 1) : 0;
  let d = "";
  let pen = false;
  values.forEach((v, i) => {
    if (v === null || !Number.isFinite(v)) {
      pen = false;
      return;
    }
    const x = values.length > 1 ? i * step : w / 2;
    const y = h - (Math.min(v, max) / max) * h;
    d += `${pen ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)} `;
    pen = true;
  });
  return d.trim();
}

function Axis({ labels, max, fmt }: { labels: string[]; max: number; fmt: (v: number) => string }) {
  const n = labels.length;
  const pick = n <= 3 ? labels.map((_, i) => i) : [0, Math.floor((n - 1) / 2), n - 1];
  return (
    <div className="chart-axis">
      <span className="muted">max {fmt(max)}</span>
      <div className="chart-x">
        {pick.map((i) => (
          <span key={i} className="muted">{labels[i]}</span>
        ))}
      </div>
    </div>
  );
}

export interface BarSeries {
  label: string;
  t: string;
  total: number;
  part?: number; // drawn on top in the "bad" colour, e.g. errors
}

export function BarChart({ points, bucketSeconds, fmt, title, partLabel }: {
  points: BarSeries[]; bucketSeconds: number; fmt: (v: number) => string; title: string; partLabel?: string;
}) {
  const max = niceMax(Math.max(0, ...points.map((p) => p.total)));
  const bw = W / Math.max(points.length, 1);
  return (
    <figure className="chart">
      <figcaption>{title}{partLabel && <span className="legend"><i className="sw bad" /> {partLabel}</span>}</figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
        aria-label={`${title}: ${points.length} buckets, peak ${fmt(Math.max(0, ...points.map((p) => p.total)))}`}>
        {points.map((p, i) => {
          const h = (p.total / max) * H;
          const eh = p.part ? (Math.min(p.part, p.total) / max) * H : 0;
          return (
            <g key={p.t}>
              <title>{`${bucketLabel(p.t, bucketSeconds)} · ${fmt(p.total)}${p.part ? ` (${partLabel}: ${p.part})` : ""}`}</title>
              <rect className="bar-total" x={i * bw + bw * 0.15} y={H - h} width={bw * 0.7} height={h} />
              {eh > 0 && <rect className="bar-part" x={i * bw + bw * 0.15} y={H - eh} width={bw * 0.7} height={eh} />}
            </g>
          );
        })}
      </svg>
      <Axis labels={points.map((p) => bucketLabel(p.t, bucketSeconds))} max={max} fmt={fmt} />
    </figure>
  );
}

export function LineChart({ points, bucketSeconds, fmt, title }: {
  points: { t: string; v: number | null }[]; bucketSeconds: number; fmt: (v: number) => string; title: string;
}) {
  const vals = points.map((p) => p.v);
  const max = niceMax(Math.max(0, ...vals.filter((v): v is number => v !== null)));
  const step = points.length > 1 ? W / (points.length - 1) : 0;
  return (
    <figure className="chart">
      <figcaption>{title}</figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${title}, max ${fmt(max)}`}>
        <path className="line" d={linePath(vals, max)} vectorEffect="non-scaling-stroke" />
        {points.map((p, i) =>
          p.v === null ? null : (
            <circle key={p.t} className="dot" cx={points.length > 1 ? i * step : W / 2} cy={H - (p.v / max) * H} r={3}
              vectorEffect="non-scaling-stroke">
              <title>{`${bucketLabel(p.t, bucketSeconds)} · ${fmt(p.v)}`}</title>
            </circle>
          ),
        )}
      </svg>
      <Axis labels={points.map((p) => bucketLabel(p.t, bucketSeconds))} max={max} fmt={fmt} />
    </figure>
  );
}