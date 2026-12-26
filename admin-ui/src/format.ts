export const inr = (n: number) =>
  "₹" +
  n.toLocaleString("en-IN", {
    minimumFractionDigits: n < 1 && n > 0 ? 4 : 2,
    maximumFractionDigits: n < 1 && n > 0 ? 4 : 2,
  });

export const num = (n: number) => n.toLocaleString("en-IN");

export const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString("en-IN") : "—";

export const policyLabel = (p: string) =>
  ({ cheapest: "Cheapest", fastest: "Fastest", best_quality: "Best quality" })[
    p
  ] ?? p;
