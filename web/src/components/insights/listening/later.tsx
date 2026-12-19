"use client";

/**
 * Sonara Insights (Phase 43), W1: parts far down a page ask the server only when somebody gets near them. Their place is
 * kept (`height`), so nothing above moves. Printing and browsers without the observer draw everything.
 */
import { type ReactNode, useEffect, useRef, useState } from "react";
import { cn } from "@/lib/utils";

export function Later({ height, children, className }: { height: number; children: ReactNode; className?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    const element = box.current;
    if (near || !element) return;
    const observer = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && setNear(true), { rootMargin: "600px 0px" });
    observer.observe(element);
    const all = () => setNear(true);
    window.addEventListener("beforeprint", all);
    return () => {
      observer.disconnect();
      window.removeEventListener("beforeprint", all);
    };
  }, [near]);
  return (
    <div ref={box} className={cn("min-w-0", className)} style={near ? undefined : { minHeight: height }}>
      {near && children}
    </div>
  );
}
