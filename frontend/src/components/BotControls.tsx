import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import { api, type CommandType, type Status } from "@/api/client"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { humanize } from "@/lib/format"

const LABEL: Record<CommandType, string> = {
  pause: "Pause bot",
  resume: "Resume bot",
  stop_new_trades: "Stop new trades",
  allow_new_trades: "Allow new trades",
}

const EXPLAIN: Record<CommandType, string> = {
  pause: "Suspends all scheduled trading activity.",
  resume: "Resumes scheduled trading activity.",
  stop_new_trades: "Blocks new entries. Existing positions stay managed.",
  allow_new_trades: "Allows new entries again (risk engine still applies).",
}

// Two-step, in-page confirmation (no browser dialogs). The command is applied by the engine,
// so the UI shows "pending" until the engine confirms it.
export function BotControls({ bot }: { bot: Status["bot"] }) {
  const qc = useQueryClient()
  const [confirming, setConfirming] = useState<CommandType | null>(null)
  const [lastId, setLastId] = useState<number | null>(null)

  const send = useMutation({
    mutationFn: (type: CommandType) => api.sendCommand(type, "dashboard operator action"),
    onSuccess: (cmd) => {
      setLastId(cmd.id)
      setConfirming(null)
      void qc.invalidateQueries({ queryKey: ["status"] })
    },
  })

  const last = useQuery({
    queryKey: ["command", lastId],
    queryFn: () => api.command(lastId!),
    enabled: lastId !== null,
    refetchInterval: (q) => (q.state.data?.status === "pending" ? 1000 : false),
  })

  const known = bot.paused !== null && bot.new_entries_blocked !== null
  const actions: CommandType[] = known
    ? [bot.paused ? "resume" : "pause", bot.new_entries_blocked ? "allow_new_trades" : "stop_new_trades"]
    : []

  return (
    <Card data-testid="bot-controls">
      <CardHeader>
        <CardTitle className="text-sm">Bot controls</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <dl className="grid grid-cols-2 gap-y-1">
          <dt className="text-muted-foreground">Bot</dt>
          <dd data-testid="bot-paused">
            {bot.paused === null ? "Unknown" : bot.paused ? "Paused" : "Running"}
          </dd>
          <dt className="text-muted-foreground">New entries</dt>
          <dd data-testid="bot-entries">
            {bot.new_entries_blocked === null ? "Unknown" : bot.new_entries_blocked ? "Blocked" : "Allowed"}
          </dd>
        </dl>

        {!known && (
          <p className="text-xs text-muted-foreground">
            Controls are unavailable until the engine has reported state.
          </p>
        )}

        {confirming ? (
          <div className="space-y-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-3">
            <p className="text-xs">
              <span className="font-medium">{LABEL[confirming]}?</span> {EXPLAIN[confirming]}
            </p>
            <div className="flex gap-2">
              <Button size="sm" onClick={() => send.mutate(confirming)} disabled={send.isPending}>
                Confirm
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirming(null)}>
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap gap-2">
            {actions.map((a) => (
              <Button key={a} size="sm" variant="outline" onClick={() => setConfirming(a)}>
                {LABEL[a]}
              </Button>
            ))}
          </div>
        )}

        {send.isError && <p className="text-xs text-red-400">Command failed to send.</p>}
        {last.data && (
          <p data-testid="last-command" className="text-xs text-muted-foreground">
            Last command: {humanize(last.data.type)} — <span className="font-medium">{last.data.status}</span>
            {last.data.status === "pending" && " (waiting for engine)"}
          </p>
        )}
      </CardContent>
    </Card>
  )
}
