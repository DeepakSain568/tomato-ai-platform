import { api } from "../api";
import { Card, ErrorBanner } from "../components/ui";
import { when } from "../format";
import type { AuditEntry } from "../types";
import { useAsync } from "../useAsync";

export function AuditTable({ rows }: { rows: AuditEntry[] }) {
  if (rows.length === 0)
    return <p className="muted">No changes recorded yet.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>When</th>
            <th>Actor</th>
            <th>Action</th>
            <th>Entity</th>
            <th>Detail</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{when(r.at)}</td>
              <td>{r.actor}</td>
              <td>{r.action}</td>
              <td>
                {r.entity} <code className="muted">{r.entity_id}</code>
              </td>
              <td>
                <code className="detail">{JSON.stringify(r.detail)}</code>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Audit() {
  const { data, error } = useAsync(api.audit);
  return (
    <>
      <div className="page-head">
        <h1>Audit log</h1>
      </div>
      <ErrorBanner error={error} />
      <Card>{data && <AuditTable rows={data} />}</Card>
    </>
  );
}
