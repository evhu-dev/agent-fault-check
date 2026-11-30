(function () {
  var CACHE_KEY = "afc_latest_release_v1";

  function applyTag(tag, url) {
    if (!tag) return;
    document.querySelectorAll("[data-release-tag]").forEach(function (el) {
      el.textContent = tag;
    });
    if (url) {
      document.querySelectorAll("[data-release-link]").forEach(function (el) {
        el.href = url;
      });
    }
  }

  try {
    var cached = sessionStorage.getItem(CACHE_KEY);
    if (cached) {
      var parsed = JSON.parse(cached);
      if (parsed && parsed.tag) {
        applyTag(parsed.tag, parsed.url);
        return;
      }
    }
  } catch (e) {}

  fetch("https://api.github.com/repos/evhu-dev/agent-fault-check/releases/latest")
    .then(function (res) { return res.ok ? res.json() : null; })
    .then(function (data) {
      if (!data || !data.tag_name) return;
      applyTag(data.tag_name, data.html_url);
      try {
        sessionStorage.setItem(CACHE_KEY, JSON.stringify({ tag: data.tag_name, url: data.html_url }));
      } catch (e) {}
    })
    .catch(function () {});
})();
