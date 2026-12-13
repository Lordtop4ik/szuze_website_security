"use strict";

// Пасхалки: приветствие в консоли и утиный дождь по коду Konami (↑↑↓↓←→←→BA).
console.log("%c🦆 Кря! Раз ты здесь, ты тоже отладчик.", "font-size: 16px; font-weight: bold;");
console.log("Ловушки для ботов не трогай: утка всё записывает.");

const konami = ["ArrowUp", "ArrowUp", "ArrowDown", "ArrowDown", "ArrowLeft", "ArrowRight", "ArrowLeft", "ArrowRight", "KeyB", "KeyA"];
let konamiStep = 0;

function duckRain() {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  for (let index = 0; index < 40; index += 1) {
    const duck = document.createElement("span");
    duck.className = "duck-drop";
    duck.setAttribute("aria-hidden", "true");
    duck.textContent = "🦆";
    duck.style.left = `${Math.random() * 95}vw`;
    duck.style.animationDelay = `${Math.random() * 1.5}s`;
    duck.addEventListener("animationend", () => duck.remove());
    document.body.append(duck);
  }
}

document.addEventListener("keydown", event => {
  if (event.target.closest?.("input, textarea, select, canvas, dialog")) return;
  konamiStep = event.code === konami[konamiStep] ? konamiStep + 1 : Number(event.code === konami[0]);
  if (konamiStep === konami.length) {
    konamiStep = 0;
    duckRain();
  }
});
