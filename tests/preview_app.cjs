const assert = require("node:assert/strict");
let mode = "", active, restored, detached, marker;
const previous = {};
globalThis.setTimeout = fn => fn();
globalThis.innerWidth = globalThis.innerHeight = 900;
const image = {
    crop(){return this}, isEmpty(){return false},
    toBitmap(){return mode === "stale" ? [] : [3,2,1,255]},
    toPNG(){return Buffer.from("PNG")}
};
const contents = {getZoomFactor:()=>1,invalidate(){},capturePage:()=>image};
const realRequire = require;
require = name => name === "@electron/remote" ? {getCurrentWebContents:()=>contents} :
    name === "crypto" ? {createHash:()=>({update:()=>({digest:()=>(mode==="changed"?"1":"0").repeat(64)})})} : realRequire(name);
const crypto = {getRandomValues:()=>[1,2,3]};
const output = {innerText:"0"};
const slider = {matches:()=>true, dispatchEvent(){output.innerText=this.value}};
const win = {addEventListener(){}, console:{log(){},warn(){},error(){}}, Event, getComputedStyle:()=>({})};
const doc = {readyState:"complete",defaultView:win,documentElement:{dataset:{theme:"dark"}}};
doc.body = {ownerDocument:doc, innerText:"rendered", querySelector:s=>s==="#slider"?slider:output};
const box = {left:10,top:10,right:340,bottom:440};
const frame = {contentDocument:doc, parentElement:{getAttribute:()=>"w.html"},
    getBoundingClientRect:()=>box, isConnected:true, contains:()=>true, scrollIntoView(){},srcdoc:"html"};
const root = {style:{},getBoundingClientRect:()=>box,querySelectorAll:()=>mode==="timeout"?[]:[frame]};
const document = {body:{classList:{contains:()=>true},append(){marker=true}},createElement:()=>({style:{}, remove(){marker=false}}),elementFromPoint:()=>frame};
const file={path:"a.md"};
const leaf={view:{file,getMode:()=>"preview",currentMode:{applyScroll(){}},containerEl:{querySelector:()=>root}},
    openFile(){workspace.activeLeaf=this},detach(){detached=true}};
const workspace={getLeaf:()=>leaf,setActiveLeaf(old){restored=old===previous}};
const app = {workspace,plugins:{enabledPlugins:new Set(["js-engine"])},
    vault:{getFileByPath:()=>file,readBinary:()=>[],read:()=>"html"},
    metadataCache:{getFileCache:()=>({embeds:[{link:"w.html",position:{start:{line:10}}}]}),
        getFirstLinkpathDest:()=>({path:"w.html",extension:"html"})}};
const run = () => /*PREVIEW*/;
(async()=>{
    for (const [state,error] of [["hidden",/hidden/],["changed",/content changed/],["stale",/Stale screenshot/],["timeout",/render timeout/],["ok",null]]) {
        mode=state;
        document.visibilityState=mode==="hidden"?"hidden":"visible";
        workspace.activeLeaf=previous;
        detached=restored=marker=false;
        if (error) await assert.rejects(run,error);
        else process.stdout.write(JSON.stringify(JSON.parse(await run())));
        assert.equal(detached,!["hidden","changed"].includes(mode));
        assert.equal(restored,detached);
        assert.equal(marker,false);
    }
})().catch(e=>{console.error(e);process.exitCode=1});
