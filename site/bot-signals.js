"use strict";

// Общие признаки автоматизации для каталога и форм. Берутся только надёжные,
// чтобы не задеть обычных людей.
function detectAutomation() {
  const reasons = [];
  if (navigator.webdriver) reasons.push("navigator");
  if (/HeadlessChrome|PhantomJS/i.test(navigator.userAgent)) reasons.push("headless-ua");
  if (navigator.languages?.length === 0) reasons.push("no-languages");
  const markers = ["_phantom", "callPhantom", "__nightmare", "domAutomation", "domAutomationController",
    "_selenium", "__selenium_unwrapped", "__webdriver_evaluate", "__playwright__binding__", "__pwInitScripts"];
  if (markers.some(name => name in window) || Object.keys(document).some(key => key.startsWith("$cdc_"))) {
    reasons.push("tool-marker");
  }
  return reasons;
}

// Признаки того, что браузер пытаются замаскировать (stealth-плагины подменяют navigator).
// Они менее надёжны: расширения приватности тоже могут менять navigator,
// поэтому по ним форма только отклоняется, без бана.
function detectTampering() {
  const reasons = [];
  if (Object.getOwnPropertyNames(navigator).includes("webdriver")) reasons.push("patched-navigator");
  const getter = Object.getOwnPropertyDescriptor(Navigator.prototype, "webdriver")?.get;
  if (getter && !Function.prototype.toString.call(getter).includes("[native code]")) reasons.push("patched-getter");
  // В чистом iframe свой navigator: расхождение с основным окном означает подмену.
  const frame = document.createElement("iframe");
  frame.hidden = true;
  document.body.append(frame);
  const clean = frame.contentWindow?.navigator;
  if (clean && Boolean(clean.webdriver) !== Boolean(navigator.webdriver)) reasons.push("iframe-mismatch");
  frame.remove();
  return reasons;
}
