// Build from the same pinned Lucide package as the Android resources.
const fs = require("fs"), lucide = require("lucide");
const names = ("PanelsTopLeft Monitor Smartphone Network Settings2 Copy ArrowUpRight RefreshCw Link " +
    "MonitorUp ShieldCheck FolderOpen Send MousePointer2 X CircleStop Pause Play Search " +
    "Wifi Laptop AppWindow ClipboardPaste Plus Check Radio Unplug Bell ArrowRight Power " +
    "Maximize Minimize ZoomIn ZoomOut Scan Eye MousePointer Signal").split(" ");
const icons = Object.fromEntries(names.map(name => {
    const svg = lucide[name][2].map(([tag, a]) =>
        "<" + tag + " " + Object.entries(a).map(([k,v]) => k+'="'+v+'"').join(" ") + "/>").join("");
    return [name, svg];
}));
fs.writeFileSync("desktop_icons.json", JSON.stringify(icons, null, 2)+"\n");
