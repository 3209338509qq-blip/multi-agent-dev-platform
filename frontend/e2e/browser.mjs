import { chromium, webkit } from "playwright";

const engine = process.env.MADP_E2E_BROWSER ?? "chromium";
if (engine !== "chromium" && engine !== "webkit") {
  throw new Error("MADP_E2E_BROWSER must be chromium or webkit");
}
export const browserType = engine === "webkit" ? webkit : chromium;

// Option+Tab includes links and buttons under macOS WebKit's default keyboard preferences.
export const nextControlKey = process.platform === "darwin" && engine === "webkit" ? "Alt+Tab" : "Tab";
