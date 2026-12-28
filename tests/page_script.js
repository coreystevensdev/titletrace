// Runs the page's own script against a stand-in document and one canned reply,
// then prints what a visitor would see.
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const html = fs.readFileSync(path.join(__dirname, "../src/titletrace/web/index.html"), "utf8");
const element = id => {
  const classes = new Set(id === "msg" ? ["hidden"] : []);
  return {
    value: "", placeholder: "", innerHTML: "", textContent: "", hidden: false, style: {},
    classList: {add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c)},
    addEventListener(type, run) { this[type] = run; },
  };
};
const elements = {};
const $ = id => elements[id] ??= element(id);

vm.runInNewContext(html.match(/<script>([\s\S]*)<\/script>/)[1], {
  document: {getElementById: $, querySelectorAll: () => []},
  fetch: async () => ({json: async () => JSON.parse(process.argv[2])}),
});

$("addr").value = "any address";
$("form").submit({preventDefault() {}});
setTimeout(() => console.log(JSON.stringify({
  badge: $("modeBadge").textContent,
  why: $("modeWhy").textContent,
  hint: $("hint").textContent,
  message: $("msg").classList.contains("hidden") ? null : $("msg").textContent,
  trace: $("trace").classList.contains("on") ? $("trace").innerHTML : "",
})), 20);
