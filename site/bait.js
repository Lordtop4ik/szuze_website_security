"use strict";

// Приманка для ботов, которые выполняют JavaScript: ссылка появляется только после
// отрисовки страницы. Человек и скринридер её не видят и не могут выбрать.
const baitLink = document.createElement("a");
baitLink.className = "aux-field";
baitLink.href = "/api/traps/golden-duck";
baitLink.rel = "nofollow";
baitLink.tabIndex = -1;
baitLink.setAttribute("aria-hidden", "true");
baitLink.textContent = "Золотая утка за 1 ₽";
document.body.append(baitLink);
