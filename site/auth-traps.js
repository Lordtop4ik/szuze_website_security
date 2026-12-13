"use strict";

// Детект ботов на формах входа и регистрации. Сервер отклоняет отправку, если
// в client_signals есть "webdriver=1" (FormGuard.check_client_signals).
// Поведенческие признаки только отклоняют отправку и не банят адрес.
const MIN_FILL_MS = 1000;
const clientSignals = document.querySelector("#client-signals");
const authForm = document.querySelector(".auth-form");
const openedAt = performance.now();
let humanInput = false;

function writeSignals(reasons) {
  clientSignals.value = reasons.length ? `webdriver=1;${reasons.join(",")}` : "webdriver=0";
}

if (clientSignals && authForm) {
  writeSignals([...detectAutomation(), ...detectTampering()]);
  for (const type of ["pointerdown", "keydown", "click"]) {
    document.addEventListener(type, event => { humanInput ||= event.isTrusted; }, true);
  }
  authForm.addEventListener("submit", () => {
    const reasons = [...detectAutomation(), ...detectTampering()];
    if (!humanInput) reasons.push("no-input");
    if (performance.now() - openedAt < MIN_FILL_MS) reasons.push("too-fast");
    writeSignals(reasons);
  });
}
