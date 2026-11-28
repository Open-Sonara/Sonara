"use client";

import { Download, Share, Smartphone } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { create } from "zustand";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { installState, type InstallState } from "@/lib/pwa/install";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

const usePwaStore = create<{ prompt: BeforeInstallPromptEvent | null; installed: boolean }>()(() => ({ prompt: null, installed: false }));

if (typeof window !== "undefined") {
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault(); // keep it for our own "Install app" entry
    usePwaStore.setState({ prompt: event as BeforeInstallPromptEvent });
  });
  window.addEventListener("appinstalled", () => usePwaStore.setState({ prompt: null, installed: true }));
}

/** Registers the service worker (production builds) and offers "Reload" when a new version is ready. */
export function ServiceWorkerManager() {
  useEffect(() => {
    if (process.env.NODE_ENV !== "production" || !("serviceWorker" in navigator) || !window.isSecureContext) return;
    let registration: ServiceWorkerRegistration | null = null;
    let reloadRequested = false;
    const offer = (worker: ServiceWorker) => {
      toast("A new version of Sonara is available.", {
        id: "sw-update",
        duration: Number.POSITIVE_INFINITY,
        action: {
          label: "Reload",
          onClick: () => {
            reloadRequested = true;
            worker.postMessage({ type: "SKIP_WAITING" });
          },
        },
      });
    };
    const onControllerChange = () => {
      if (reloadRequested) window.location.reload();
    };
    navigator.serviceWorker.addEventListener("controllerchange", onControllerChange);
    navigator.serviceWorker
      .register("/sw.js", { scope: "/", updateViaCache: "none" })
      .then((reg) => {
        registration = reg;
        if (reg.waiting && navigator.serviceWorker.controller) offer(reg.waiting);
        reg.addEventListener("updatefound", () => {
          const worker = reg.installing;
          worker?.addEventListener("statechange", () => {
            // A new worker waiting while an old one controls the page: an update, not the first install.
            if (worker.state === "installed" && navigator.serviceWorker.controller) offer(worker);
          });
        });
      })
      .catch(() => undefined);
    const timer = window.setInterval(() => void registration?.update().catch(() => undefined), 30 * 60_000);
    return () => {
      window.clearInterval(timer);
      navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
    };
  }, []);
  return null;
}

function useInstallState(): InstallState {
  const prompt = usePwaStore((s) => s.prompt);
  const installed = usePwaStore((s) => s.installed);
  const [state, setState] = useState<InstallState>("unavailable");
  useEffect(() => {
    const standalone = installed || window.matchMedia("(display-mode: standalone)").matches || (navigator as Navigator & { standalone?: boolean }).standalone === true;
    const next = installState({ standalone, hasPrompt: Boolean(prompt), userAgent: navigator.userAgent, maxTouchPoints: navigator.maxTouchPoints ?? 0, secure: window.isSecureContext });
    queueMicrotask(() => setState(next));
  }, [prompt, installed]);
  return state;
}

/** "Install app" (or iOS "Add to Home Screen" steps) in the account menu, only where it's possible. */
export function InstallMenuItem() {
  const state = useInstallState();
  const prompt = usePwaStore((s) => s.prompt);
  const [iosHelp, setIosHelp] = useState(false);
  if (state === "prompt" && prompt) {
    return (
      <DropdownMenuItem
        onSelect={() => {
          void prompt.prompt();
          void prompt.userChoice.finally(() => usePwaStore.setState({ prompt: null }));
        }}
      >
        <Download aria-hidden /> Install app
      </DropdownMenuItem>
    );
  }
  if (state === "ios") {
    return (
      <>
        <DropdownMenuItem onSelect={() => setIosHelp(true)}>
          <Smartphone aria-hidden /> Add to Home Screen
        </DropdownMenuItem>
        <Dialog open={iosHelp} onOpenChange={setIosHelp}>
          <DialogContent className="sm:max-w-sm">
            <DialogHeader>
              <DialogTitle>Add Sonara to your Home Screen</DialogTitle>
              <DialogDescription>It then opens full screen, like an app.</DialogDescription>
            </DialogHeader>
            <ol className="grid gap-2 text-sm">
              <li className="flex items-center gap-2">
                1. Tap <Share className="inline size-4" aria-label="the Share button" /> Share in Safari’s toolbar.
              </li>
              <li>2. Scroll down and tap “Add to Home Screen”.</li>
              <li>3. Tap “Add”.</li>
            </ol>
            <p className="text-xs text-muted-foreground">On iPhone and iPad, music stops when you leave the app for a while, and iOS may delete saved offline music after weeks without use.</p>
          </DialogContent>
        </Dialog>
      </>
    );
  }
  return null;
}
