"use client";

import { useParams } from "next/navigation";
import { EmptyState } from "@/components/ui/states";
import { WrappedView } from "@/components/stats/wrapped-view";
import { Gift } from "lucide-react";

export default function WrappedYearPage() {
  const { year } = useParams<{ year: string }>();
  const y = Number(year);
  if (!Number.isInteger(y) || y < 2000 || y > 2100) return <EmptyState icon={Gift} title="That isn’t a year Wrapped can show" />;
  return <WrappedView year={y} month={null} />;
}
