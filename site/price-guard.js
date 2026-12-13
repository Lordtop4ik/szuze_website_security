"use strict";

// Защита цен от парсинга: между символами цены вставляются скрытые цифры-приманки.
// Человек и скринридер их не видят (display: none), а textContent и разбор HTML получают мусор.
// Имя класса приманки случайное при каждой загрузке, чтобы его нельзя было зашить в парсер.
// Это усложняет парсинг разметки, но не заменяет серверную защиту: /api/products отдаёт цены как есть.
const priceDecoyClass = `p${Math.random().toString(36).slice(2, 10)}`;
const priceDecoyStyle = document.createElement("style");
priceDecoyStyle.textContent = `.${priceDecoyClass} { display: none !important; }`;
document.head.append(priceDecoyStyle);

function renderPrice(element, text) {
  element.replaceChildren();
  for (const char of text) {
    element.append(char);
    if (/\d/.test(char)) {
      const decoy = document.createElement("span");
      decoy.className = priceDecoyClass;
      decoy.setAttribute("aria-hidden", "true");
      decoy.textContent = Math.floor(Math.random() * 10);
      element.append(decoy);
    }
  }
}
