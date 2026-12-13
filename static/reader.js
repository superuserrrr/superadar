const topicFilter = document.querySelector(".topic-filter");
if (topicFilter) {
  const narrowScreen = matchMedia("(max-width: 740px)");
  const fitFilters = () => { topicFilter.open = !narrowScreen.matches; };
  fitFilters();
  narrowScreen.addEventListener("change", fitFilters);
}

const text = document.querySelector("[data-resume-url]");
if (text) {
  const size = document.querySelector("#reading-size");
  size.hidden = false;
  size.addEventListener("click", () => {
    const enlarged = text.classList.toggle("enlarged");
    size.textContent = enlarged ? "Reducir texto" : "Aumentar texto";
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
