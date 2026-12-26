import { useEffectEvent, useLayoutEffect, useRef } from "react";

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
      } else if (event.key === "Tab") {
        // Saving, retries and switches between forms can change the available controls.
        const stops = tabStops(dialog);
        const index = stops.findIndex(node => node === document.activeElement);
        if (index < 0 || index === (event.shiftKey ? 0 : stops.length - 1)) {
          event.preventDefault();
          (stops[event.shiftKey ? stops.length - 1 : 0] ?? dialog).focus();
        }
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
