"use client";

/**
 * Sonara Watch (Phase 37), WD: choosing when snoozed Discovery Inbox items come back (tomorrow, in a week, in a month,
 * or on a day up to a year ahead). The server refuses times in the past or more than 365 days ahead.
 */
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { latestSnoozeDay, localDay, SNOOZE_CHOICES, snoozeUntil, type SnoozeChoice } from "@/lib/watch/discovery";

export function SnoozeDialog({
  open,
  count,
  busy,
  onOpenChange,
  onSnooze,
}: {
  open: boolean;
  /** How many items are snoozed together. */
  count: number;
  busy?: boolean;
  onOpenChange: (open: boolean) => void;
  /** The end of the snooze, as an ISO time. */
  onSnooze: (until: string) => void;
}) {
  const id = useId();
  const [choice, setChoice] = useState<SnoozeChoice["key"]>("tomorrow");
  const [day, setDay] = useState("");
  const now = new Date();
  const until = snoozeUntil(choice, now, day);
  const tomorrow = new Date(now);
  tomorrow.setDate(tomorrow.getDate() + 1);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" data-testid="snooze-dialog">
        <DialogHeader>
          <DialogTitle>{count === 1 ? "Snooze this item" : `Snooze ${count} items`}</DialogTitle>
          <DialogDescription>Snoozed items leave your inbox and come back on their own.</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (until) onSnooze(until);
          }}
        >
          <RadioGroup value={choice} onValueChange={(v) => setChoice(v as SnoozeChoice["key"])} aria-label="Snooze until">
            {SNOOZE_CHOICES.map((c) => (
              <div key={c.key} className="flex items-center gap-2">
                <RadioGroupItem value={c.key} id={`${id}-${c.key}`} />
                <Label htmlFor={`${id}-${c.key}`} className="font-normal">
                  {c.label}
                </Label>
              </div>
            ))}
          </RadioGroup>
          {choice === "custom" && (
            <div className="grid gap-1.5">
              <Label htmlFor={`${id}-day`}>Bring it back on</Label>
              <Input
                id={`${id}-day`}
                type="date"
                value={day}
                min={localDay(tomorrow)}
                max={latestSnoozeDay(now)}
                onChange={(e) => setDay(e.target.value)}
                aria-describedby={`${id}-day-hint`}
                required
              />
              <p id={`${id}-day-hint`} className="text-[0.8rem] text-muted-foreground">
                At 8:00 that morning, up to a year ahead.
              </p>
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={!until || busy}>
              {busy ? "Snoozing…" : "Snooze"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
