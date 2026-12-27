import { useEffectEvent, useLayoutEffect, useRef, type MouseEvent } from "react";

// WebKit does not focus a button on pointer activation. Give the dialog the
// same return target whether the trigger was clicked, tapped or keyboard-driven.
export function modalTrigger(open: () => void) {
  return (event: MouseEvent<HTMLButtonElement>) => {
    event.currentTarget.focus({ preventScroll: true });
    open();
  };
}

function tabStops(dialog: HTMLElement) {
  const controls = dialog.querySelectorAll<HTMLElement>("button, input, textarea, select, a[href], [tabindex]");
  return Array.from(controls).filter(node =>
    node.tabIndex >= 0 && !node.matches(":disabled") && node.getClientRects().length > 0,
  );
}

export function useModalDialog(onDismiss: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  const dismiss = useEffectEvent(onDismiss);

  useLayoutEffect(() => {
    const dialog = ref.current!;
    const opener = document.activeElement;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    function focusFirst() {
      (tabStops(dialog)[0] ?? dialog).focus({ preventScroll: true });
    }
    focusFirst();

    function onFocusIn(event: FocusEvent) {
      if (event.target instanceof Node && !dialog.contains(event.target)) focusFirst();
    }

    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        event.preventDefault();
        dismiss();
      } else if (event.key === "Tab" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        // Native Tab traversal can skip buttons on macOS. Re-read on every
        // keystroke since saving or switching forms changes the available stops.
        const stops = tabStops(dialog);
        const index = stops.findIndex(node => node === document.activeElement);
        const next = event.shiftKey ? (index <= 0 ? stops.length - 1 : index - 1)
          : (index === stops.length - 1 ? 0 : index + 1);
        event.preventDefault();
        const target = stops[next] ?? dialog;
        target.focus({ preventScroll: true });
        // Native focus scrolling in WebKit can hide fields behind sticky headers.
        target.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }
    document.addEventListener("focusin", onFocusIn);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("focusin", onFocusIn);
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = overflow;
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);
  return ref;
}
