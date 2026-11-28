"use client";

import { useParams } from "next/navigation";
import { EmptyState } from "@/components/ui/states";
import { WrappedView } from "@/components/stats/wrapped-view";
import { Gift } from "lucide-react";

export default function WrappedMonthPage() {
  const { year, month } = useParams<{ year: string; month: string }>();
  const y = Number(year);
  const m = Number(month);
  if (!Number.isInteger(y) || y < 2000 || y > 2100 || !Number.isInteger(m) || m < 1 || m > 12) {
    return <EmptyState icon={Gift} title="That isn’t a month Wrapped can show" />;
  }
  return <WrappedView year={y} month={m} />;
}
