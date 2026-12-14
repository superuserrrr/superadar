const refresh = document.getElementById("page-refresh");
if (refresh) {
  refresh.addEventListener("click", () => window.location.reload());
  refresh.hidden = false;
}

const alerts = document.querySelector(".alerts-fold");
if (alerts) {
  const wide = matchMedia("(min-width: 521px)");
  alerts.open = wide.matches;
  wide.addEventListener("change", (event) => { alerts.open = event.matches; });
}

const text = document.querySelector("[data-resume-url]");
if (text) {
  const size = document.querySelector("#reading-size");
  const sizeKey = "superradar-reading-size";
  const setSize = (enlarged) => {
    text.classList.toggle("enlarged", enlarged);
    size.setAttribute("aria-pressed", String(enlarged));
  };
  try {
    setSize(localStorage.getItem(sizeKey) === "large");
  } catch {
    setSize(false);
  }
  size.hidden = false;
  size.addEventListener("click", () => {
    const enlarged = !text.classList.contains("enlarged");
    setSize(enlarged);
    try {
      localStorage.setItem(sizeKey, enlarged ? "large" : "normal");
    } catch {
      // The current article keeps its chosen size if local storage is unavailable.
    }
  });

  const resume = document.querySelector("#resume-reading");
  if (resume) {
    resume.hidden = false;
    resume.addEventListener("click", () => {
      const start = scrollY + text.getBoundingClientRect().top;
      window.scrollTo(0, start + text.offsetHeight * Number(resume.dataset.position) / 100);
    });
  }

  let pending;
  let position = null;
  let saved = null;
  const persist = () => {
    if (position === null || position === saved) return;
    saved = position;
    fetch(text.dataset.resumeUrl, {
      method: "POST",
      body: new URLSearchParams({csrf: text.dataset.csrf, position: String(position)}),
      keepalive: true
    }).catch(() => { saved = null; });
  };
  window.addEventListener("scroll", () => {
    const top = text.getBoundingClientRect().top;
    if (top > 0) return;
    position = Math.min(100, Math.round(-top / text.offsetHeight * 100));
    clearTimeout(pending);
    pending = setTimeout(persist, 600);
  }, {passive: true});
  window.addEventListener("pagehide", persist);
}
