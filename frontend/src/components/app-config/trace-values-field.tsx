/* Copyright 2026 Marimo. All rights reserved. */
import type { Control } from "react-hook-form";
import { Checkbox } from "@/components/ui/checkbox";
import {
  FormControl,
  FormDescription,
  FormItem,
  FormLabel,
} from "@/components/ui/form";
import type { UserConfig } from "@/core/config/config-schema";
import { formItemClasses } from "./common";
import { IsOverridden, OverriddenFormField } from "./is-overridden";

/** The setting that turns value tracing on and off. */
export const TraceValuesField = ({
  control,
}: {
  control: Control<UserConfig>;
}) => (
  <OverriddenFormField
    control={control}
    name="runtime.trace_values"
    render={({ field, override }) => (
      <div className="settings-field flex flex-col gap-y-1">
        <FormItem className={formItemClasses}>
          <FormLabel>Trace values</FormLabel>
          <FormControl>
            <Checkbox
              data-testid="trace-values-checkbox"
              checked={override.value ?? false}
              disabled={override.isOverridden}
              onCheckedChange={(checked) => {
                field.onChange(Boolean(checked));
              }}
            />
          </FormControl>
          <IsOverridden override={override} />
        </FormItem>
        <FormDescription>
          Record expression values and exceptions while cells run, and show them
          next to the code. Applies when a cell next runs.
        </FormDescription>
      </div>
    )}
  />
);
