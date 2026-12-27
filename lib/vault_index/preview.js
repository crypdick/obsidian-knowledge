async (args, approved) => {
    // Widget iframes are same-origin. Never activate agent-authored code on the
    // strength of a path, or a digest supplied by the tool caller.
    const fail = message => { throw new Error(message); };
    const visible = () => {
        if (document.visibilityState !== "visible") fail("Obsidian window hidden; render may be stale");
    };
    visible();
    const {workspace, vault, metadataCache} = app;
    const check = async file => {
        if (!file || !Object.hasOwn(approved, file.path)) fail("Unapproved preview dependency");
        if (file.stat?.size > 1024 * 1024) fail("Preview dependency exceeds 1 MiB");
        const data = await vault.readBinary(file);
        const hash = require("crypto").createHash("sha256").update(new Uint8Array(data)).digest("hex");
        if (hash !== approved[file.path]) fail("Preview approval stale: content changed");
    };
    const file = vault.getFileByPath(args.path);
    await check(file);
    const metadata = metadataCache.getFileCache(file);
    if (!metadata) fail("Preview metadata not ready");
    const resolve = link => metadataCache.getFirstLinkpathDest(link.split("#")[0], file.path);
    if (metadata.embeds?.length > 20) fail("Preview supports at most 20 embeds");
    let line;
    for (const embed of metadata.embeds || []) {
        const dependency = resolve(embed.link);
        if (!dependency || !["html", "htm"].includes(dependency.extension.toLowerCase()))
            fail("Only reviewed HTML embeds supported");
        await check(dependency);
        if (dependency.path === args.widget) line = embed.position.start.line;
    }
    if (args.widget && line === undefined) fail("Widget not embedded in selected note");
    if (!args.widget && args.actions.some(step => step.action !== "inspect"))
        fail("Controls require a targeted widget");
    const contents = require("@electron/remote").getCurrentWebContents();
    if (contents.getZoomFactor() !== 1) fail("Preview requires 100% app zoom");
    const previous = workspace.activeLeaf;
    const leaf = workspace.getLeaf("tab");
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const guard = () => {
        visible();
        if (workspace.activeLeaf !== leaf || leaf.view.file?.path !== args.path ||
            leaf.view.getMode() !== "preview") fail("Reading view changed; stale render");
    };
    let marker, observer;
    let renderer = args.widget ? "app-embed" : "reading-view";
    try {
        await leaf.openFile(file, {active:true, state:{mode:"preview"}});
        guard();
        const view = leaf.view;
        const root = view.containerEl.querySelector(".markdown-reading-view");
        if (!root) fail("Reading view unavailable");
        root.style.width = args.width + "px";
        root.style.maxWidth = "100%";
        if (args.widget) view.currentMode.applyScroll(line);
        let frame;
        for (let attempt = 0; attempt < 50; attempt++) {
            await wait(100);
            guard();
            if (!args.widget && root.innerText.trim()) break;
            frame = Array.from(root.querySelectorAll("iframe.html-embed")).find(el =>
                resolve(el.parentElement.getAttribute("src") || "")?.path === args.widget);
            // A dedicated app can intentionally run without a global JS Engine.
            // Mount only this approved embed, and distinguish it from plugin verification.
            if (!frame && args.widget && !app.plugins.enabledPlugins.has("js-engine")) {
                const card = Array.from(root.querySelectorAll(".internal-embed[src]")).find(el =>
                    resolve(el.getAttribute("src"))?.path === args.widget);
                if (card && !card.querySelector("iframe")) {
                    renderer = "scoped-embed";
                    const fragment = vault.getFileByPath(args.widget);
                    const html = await vault.read(fragment);
                    const digest = require("crypto").createHash("sha256").update(html).digest("hex");
                    if (digest !== approved[args.widget]) fail("Stale widget approval");
                    const child = document.createElement("iframe");
                    child.className = "html-embed";
                    child.style.cssText = "width:100%;height:150px;border:0;display:block";
                    child.addEventListener("load", () => {
                        const doc = child.contentDocument;
                        if (!doc) return;
                        const fit = () => {
                            child.style.height = "0";
                            child.style.height = doc.documentElement.scrollHeight + "px";
                        };
                        fit();
                        observer = new child.contentWindow.ResizeObserver(fit);
                        observer.observe(doc.documentElement);
                    }, {once:true});
                    child.srcdoc = html;
                    card.classList.remove("file-embed","mod-generic");
                    card.replaceChildren(child);
                }
            }
            if (frame?.contentDocument?.readyState === "complete" && frame.contentDocument.body?.innerText.trim()) break;
            if (attempt % 10 === 9 && args.widget) view.currentMode.applyScroll(line);
            if (attempt === 49) fail("Preview render timeout: note or HTML embed not ready");
        }
        const target = frame || root;
        if (frame) {
            if (frame.srcdoc !== await vault.read(vault.getFileByPath(args.widget))) fail("Stale iframe");
            frame.scrollIntoView({block:"center", behavior:"instant"});
        }
        const scope = frame ? frame.contentDocument.body : root;
        const win = scope.ownerDocument.defaultView;
        const messages = [];
        const record = (type, value) => {
            if (messages.length < 20) messages.push({type, text:String(value).slice(0,512)});
        };
        if (frame) {
            win.addEventListener("error", ev => record("error", ev.message));
            win.addEventListener("unhandledrejection", ev => record("error", ev.reason));
            for (const key of ["log","warn","error"]) {
                const write = win.console[key].bind(win.console);
                win.console[key] = (...parts) => { record(key, parts.join(" ")); write(...parts); };
            }
        }
        const observations = [];
        for (const step of args.actions) {
            guard();
            const el = scope.querySelector(step.selector);
            if (!el) fail("Preview selector did not match");
            if (step.action === "click") {
                if (!el.matches('button:not(:disabled),input[type=checkbox],input[type=radio]')) fail("Not a widget button");
                el.click();
            } else if (step.action === "input") {
                if (!el.matches('input[type=range],input[type=number],input[type=text],select,textarea')) fail("Not a widget input");
                el.value = step.value;
                for (const type of ["input","change"]) el.dispatchEvent(new win.Event(type,{bubbles:true}));
            }
            await wait(80);
            const css = win.getComputedStyle(el);
            observations.push({selector:step.selector, text:el.innerText?.slice(0,1024),
                value:String(el.value ?? "").slice(0,512), color:css.color, background:css.backgroundColor,
                fontSize:css.fontSize, display:css.display, width:el.clientWidth, height:el.clientHeight});
        }
        const imageRect = () => {
            guard();
            if (!target.isConnected || (frame && frame.contentDocument?.body !== scope)) fail("Preview target replaced");
            const r = target.getBoundingClientRect(), box = root.getBoundingClientRect();
            const x = Math.ceil(Math.max(0,r.left,box.left)), y = Math.ceil(Math.max(0,r.top,box.top));
            const width = Math.floor(Math.min(innerWidth,box.right,r.right)) - x;
            const height = Math.floor(Math.min(innerHeight,box.bottom,r.bottom)) - y;
            if (width < 32 || height < 32) fail("Preview hidden or obscured");
            // Reject visible obstructions from other panes or popovers.
            for (let i = 8; i < width; i += 24) {
                for (let j = 8; j < height; j += 24) {
                    if (!target.contains(document.elementFromPoint(x+i,y+j))) fail("Preview obscured");
                }
            }
            return {x,y,width,height};
        };
        // A fresh random paint sentinel must be present in this very capture.
        await wait(150);
        const rect = imageRect();
        const [r,g,b] = crypto.getRandomValues(new Uint8Array(3));
        marker = document.createElement("div");
        marker.style.cssText = `position:fixed;left:${rect.x}px;top:${rect.y}px;width:6px;height:6px;z-index:2147483647;background:rgb(${r},${g},${b});pointer-events:none`;
        document.body.append(marker);
        contents.invalidate();
        let image;
        for (let attempt = 0; attempt < 6; attempt++) {
            await wait(200);
            image = await contents.capturePage(rect);
            if (JSON.stringify(imageRect()) !== JSON.stringify(rect) || image.isEmpty()) fail("Unstable preview");
            const pixel = image.crop({x:2,y:2,width:1,height:1}).toBitmap();
            if ([b,g,r].every((v,i)=>Math.abs(pixel[i]-v) <= 2)) break;
            if (attempt === 5) fail("Stale screenshot");
        }
        const png = image.crop({...rect,x:0,y:6,height:rect.height-6}).toPNG();
        if (png.length > 3000000) fail("Screenshot exceeds 3 MB");
        return JSON.stringify({renderer,path:args.path,widget:args.widget,theme:document.body.classList.contains("theme-dark")?"dark":"light",
            widgetTheme:scope.ownerDocument.documentElement.dataset.theme, width:target.clientWidth,
            height:target.clientHeight, text:scope.innerText.slice(0,4096), observations, console:messages,
            screenshot:png.toString("base64")});
    } finally {
        observer?.disconnect();
        marker?.remove();
        const restore = workspace.activeLeaf === leaf && leaf.view.file?.path === args.path;
        if (!leaf.view.file || leaf.view.file.path === args.path) leaf.detach();
        if (restore && previous) workspace.setActiveLeaf(previous,{focus:false});
    }
}
