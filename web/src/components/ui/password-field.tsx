"use client";

import { Check, Circle, Eye, EyeOff } from "lucide-react";
import { useState } from "react";
import { FormField } from "./form-field";
import { Input } from "./input";
import { passwordRules } from "@/lib/utils/validation";
import { cn } from "@/lib/utils";

export function PasswordInput({
  value,
  onChange,
  autoComplete,
  ...control
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  autoComplete: "new-password" | "current-password";
  "aria-invalid"?: boolean;
  "aria-describedby"?: string;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="relative">
      <Input
        {...control}
        type={visible ? "text" : "password"}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        autoComplete={autoComplete}
        className="pr-10"
        spellCheck={false}
      />
      <button
        type="button"
        onClick={() => setVisible((v) => !v)}
        aria-label={visible ? "Hide password" : "Show password"}
        aria-pressed={visible}
        className="absolute inset-y-0 right-0 grid w-10 place-items-center rounded-r-lg text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
      >
        {visible ? <EyeOff className="size-4" aria-hidden /> : <Eye className="size-4" aria-hidden />}
      </button>
    </div>
  );
}

/** New-password field with live policy hints (10–256 chars, not the username). */
export function NewPasswordField({
  label = "Password",
  value,
  onChange,
  username,
  error,
}: {
  label?: string;
  value: string;
  onChange: (value: string) => void;
  username: string;
  error?: string;
}) {
  const rules = passwordRules(value, username);
  return (
    <FormField
      label={label}
      error={error}
      hint={
        <ul className="grid gap-0.5" aria-label="Password requirements">
          {rules.map((rule) => (
            <li key={rule.id} className={cn("flex items-center gap-1.5", rule.met && "text-foreground")}>
              {rule.met ? <Check className="size-3.5 text-success" aria-hidden /> : <Circle className="size-3" aria-hidden />}
              {rule.label}
              <span className="sr-only">{rule.met ? "(met)" : "(not met)"}</span>
            </li>
          ))}
        </ul>
      }
    >
      {(control) => <PasswordInput {...control} value={value} onChange={onChange} autoComplete="new-password" />}
    </FormField>
  );
}
