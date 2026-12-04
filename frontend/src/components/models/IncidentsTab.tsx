import { useState } from 'react'
import type { ModelIncident } from '@docglow/shared-types'

interface IncidentsTabProps {
  incidents: readonly ModelIncident[]
  generatedAt?: string | null
}

const STATUS_STYLE: Record<ModelIncident['status'], string> = {
  fail: 'bg-red-500/15 text-red-600',
  error: 'bg-red-500/15 text-red-600',
  warn: 'bg-amber-500/15 text-amber-600',
}

function isOpen(incident: ModelIncident): boolean {
  return !incident.resolved_at
}

function dayLabel(days: number): string {
  return days === 1 ? '1 day' : `${days} days`
}

function IncidentTable({ rows, showResolved }: { rows: readonly ModelIncident[]; showResolved: boolean }) {
  return (
    <div className="border border-[var(--border)] rounded-lg overflow-hidden">
      <table className="w-full text-sm">
        <thead className="bg-[var(--bg)] text-left text-xs text-[var(--text-muted)]">
          <tr>
            <th className="px-4 py-2 font-medium">Test</th>
            <th className="px-4 py-2 font-medium">Status</th>
            <th className="px-4 py-2 font-medium">Failing since</th>
            <th className="px-4 py-2 font-medium">Last failed</th>
            <th className="px-4 py-2 font-medium">Duration</th>
            {showResolved && <th className="px-4 py-2 font-medium">Resolved</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map(incident => (
            <tr
              key={`${incident.test_unique_id ?? incident.test_name}-${incident.column_name ?? ''}-${incident.first_failed_at}`}
              className="border-t border-[var(--border)] align-top"
              data-testid="incident-row"
            >
              <td className="px-4 py-2">
                <div className="font-mono text-xs break-all">{incident.test_name}</div>
                {incident.column_name && (
                  <div className="text-xs text-[var(--text-muted)]">column {incident.column_name}</div>
                )}
                {incident.message && (
                  <div className="mt-1 text-xs text-[var(--text-muted)] line-clamp-2" title={incident.message}>{incident.message}</div>
                )}
              </td>
              <td className="px-4 py-2">
                <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[incident.status]}`}>
                  {incident.status}
                </span>
              </td>
              <td className="px-4 py-2 whitespace-nowrap">{incident.first_failed_at}</td>
              <td className="px-4 py-2 whitespace-nowrap">{incident.last_failed_at}</td>
              <td className="px-4 py-2 whitespace-nowrap">{dayLabel(incident.days_failing)}</td>
              {showResolved && <td className="px-4 py-2 whitespace-nowrap">{incident.resolved_at}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function IncidentsTab({ incidents, generatedAt }: IncidentsTabProps) {
  const [showResolved, setShowResolved] = useState(false)
  const open = incidents.filter(isOpen)
  const resolved = incidents.filter(i => !isOpen(i))

  return (
    <div className="space-y-4" data-testid="model-incidents-tab">
      {open.length === 0 ? (
        <div className="p-4 text-sm text-[var(--text-muted)]" data-testid="incidents-none-open">
          No open incidents in the test runs on record.
        </div>
      ) : (
        <IncidentTable rows={open} showResolved={false} />
      )}

      {resolved.length > 0 && (
        <div>
          <button
            type="button"
            className="text-sm text-[var(--text-muted)] hover:text-[var(--text)]"
            onClick={() => setShowResolved(v => !v)}
          >
            {showResolved ? 'Hide' : 'Show'} {resolved.length} resolved
          </button>
          {showResolved && (
            <div className="mt-2">
              <IncidentTable rows={resolved} showResolved />
            </div>
          )}
        </div>
      )}

      {generatedAt && (
        <p className="text-xs text-[var(--text-muted)]">Based on test runs up to {generatedAt.slice(0, 10)}.</p>
      )}
    </div>
  )
}
