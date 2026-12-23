// Execute only inside a fresh QuickJS context. No callbacks into Python or Obsidian.
// All file operations describe the pending note. Publication happens in the parent.
async function render(input) {
  const now = moment.utc(input.now);
  let path = input.path;
  const title = () => path.split("/").pop().replace(/\.md$/i, "");
  const move = name => {
    if (name.includes("{{title}}")) {
      if (path === "Untitled.md" && !input.title) throw Error("Supply title for this template");
      name = name.replaceAll("{{title}}", () => title());
    }
    path = name.endsWith(".md") ? name : name + ".md";
    return "";
  };
  // These templates combine calendar years with ISO week numbers.
  const iso = format => format.replace(/[gY]{4}-\[W\]WW/g, "GGGG-[W]WW");
  function date(format = "YYYY-MM-DD", offset = 0, reference, pattern) {
    const base = reference ? moment.utc(reference, iso(pattern), true) : now.clone();
    if (!base.isValid()) throw Error("Invalid date: " + reference);
    return base.add(offset, "days").format(iso(format));
  }
  const tp = {
    user: {}, config: {run_mode: 0}, frontmatter: {},
    date: {now: date},
    file: {
      path: () => path, find_tfile: () => null, cursor: () => "",
      get title() { return title(); },
      move, rename: name => move(path.slice(0, path.lastIndexOf("/") + 1) + name),
      include: link => expand(input.includes[link]),
    },
    system: {
      prompt(question) {
        if (/year/i.test(question)) return date("YYYY");
        if (!input.title) throw Error("Supply title for prompt: " + question);
        return input.title;
      }
    },
    obsidian: {
      stringifyYaml: fields => Object.entries(fields)
        .map(([key, value]) => JSON.stringify(key) + ": " + JSON.stringify(value) + "\n").join("")
    }
  };
  // Helpers may check for a collision. Only the atomic writer can decide that.
  const app = {vault: {getAbstractFileByPath: () => null}};
  for (const [name, script] of Object.entries(input.scripts)) {
    const module = {exports: {}};
    new Function("module", "app", script)(module, app);
    tp.user[name] = module.exports;
  }

  // Compile one async function so declarations and if blocks span tags. Keep
  // Markdown and user values out of executable source.
  async function expand(source) {
    const parts = source.split(/(<%[\s\S]*?%>)/);
    const text = [];
    let program = 'let tR = "";\n';
    for (let i = 0; i < parts.length; i++) {
      if (i % 2 === 0) {
        let part = parts[i];
        if (parts[i-1]?.endsWith("_%>")) part = part.trimStart();
        if (parts[i-1]?.endsWith("-%>")) part = part.replace(/^\r?\n/, "");
        if (parts[i+1]?.startsWith("<%_")) part = part.trimEnd();
        text.push(part.replace(/\{\{(title|date|time)(?::([^}]+))?\}\}/g,
          (_, key, fmt) => key === "title" ? title() : date(fmt || (key === "date" ? "YYYY-MM-DD" : "HH:mm"))));
        program += "tR += text[" + (text.length - 1) + "];\n";
      } else {
        const tag = parts[i].replace(/^<%[_-]?|[_-]?%>$/g, "").trim();
        program += tag.startsWith("*") ? tag.slice(1) + "\n" : "tR += (await (" + tag + ")) ?? '';\n";
      }
    }
    const AsyncFunction = (async () => {}).constructor;
    return new AsyncFunction("tp", "text", "app", program + "return tR;")(tp, text, app);
  }
  const content = await expand(input.source);
  if (!content || content.includes("<%")) throw Error("Empty or unresolved template");
  return {path, content};
}

render(request).then(note => { result = JSON.stringify(note); }, error => { failure = String(error); });
