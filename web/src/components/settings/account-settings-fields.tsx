"use client";

import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import type { AccountSettings } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";

interface Props {
  value: AccountSettings;
  onChange: (updater: (current: AccountSettings) => AccountSettings) => void;
  errors: FieldErrors;
}

export function AccountSettingsFields({ value, onChange, errors }: Props) {
  return (
    <div className="grid gap-4">
      <SwitchRow
        className="py-0"
        title="Public registration"
        description="Anyone who can reach this server can create an account. Leave off to admit people by invite only."
        control={(p) => (
          <Switch {...p} checked={value.public_registration} onCheckedChange={(public_registration) => onChange((c) => ({ ...c, public_registration }))} />
        )}
      />
      <FormField label="Role for new accounts" error={errors.default_role} hint="Applies to public registrations. Invites carry their own role.">
        {(control) => (
          <SelectField
            {...control}
            className="max-w-xs"
            value={value.default_role}
            onValueChange={(default_role) => onChange((c) => ({ ...c, default_role }))}
            options={[
              { value: "user", label: "User" },
              { value: "restricted", label: "Restricted" },
            ]}
          />
        )}
      </FormField>
    </div>
  );
}
