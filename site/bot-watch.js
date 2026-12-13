"use strict";

// JS-детект в каталоге: управляемый программой браузер сообщает о себе
// на серверную ловушку, и щит банит его адрес (по умолчанию на час).
if (typeof apiEnabled !== "undefined" && apiEnabled && detectAutomation().length) {
  navigator.sendBeacon("/api/traps/headless");
}
