/* Country patterns ("landmønstre", home/cosmetics.py) on the game map.

   A player's chosen pattern is drawn over every region filled with their
   country's colour, in a slightly lighter or darker shade of it. The server
   sends one entry per country (``skins``): the shade, the tile size, a
   rotation and an SVG path inside the tile. Each region says whose colour it
   has (``fill_nation``). The layer ignores the mouse, so clicks still reach
   the regions underneath. Used by play-screen.js and spectator.js.

   A drawn pattern (uploaded art) sends a picture (``image``) instead of a
   path: white with the strength in its transparency, filled with the shade
   by a filter. Drawn troops (``unit_skins``) are two pictures per unit: the
   "landfarge" picture in greys, multiplied by the country colour, and the
   "faste farger" picture on top. A drawn supply centre marker (``sc_skins``)
   is two pictures in the same way; each region says whose centre it is
   (``sc_nation``). */
(() => {
    "use strict";
    const ns = "http://www.w3.org/2000/svg";
    function node(tag, attributes = {}) {
        const item = document.createElementNS(ns, tag);
        for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, value);
        return item;
    }
    // ``scale``: map units per tile unit, so the pattern looks the same on
    // large and small maps (the occupation stripes use the same rule).
    function layer(defs, regions, skins, scale, prefix) {
        const group = node("g", {class: "map-skin-layer", "pointer-events": "none", "aria-hidden": "true"});
        if (!skins || typeof skins !== "object") return group;
        const ids = new Map();
        for (const region of regions || []) {
            const skin = region.fill_nation ? skins[region.fill_nation] : null;
            if (!skin || !region.path || !(skin.d || skin.image) || !skin.color) continue;
            let id = ids.get(region.fill_nation);
            if (!id) {
                id = `${prefix}-skin-${ids.size}`;
                const size = (Number(skin.size) || 10) * scale;
                const pattern = node("pattern", {id, width: size, height: size, patternUnits: "userSpaceOnUse",
                    patternTransform: `rotate(${Number(skin.rotate) || 0})`});
                if (skin.image) {
                    const filter = node("filter", {id: `${id}-tint`, x: 0, y: 0, width: 1, height: 1, "color-interpolation-filters": "sRGB"});
                    filter.append(node("feFlood", {"flood-color": skin.color}), node("feComposite", {in2: "SourceAlpha", operator: "in"}));
                    defs.append(filter);
                    pattern.append(node("image", {href: skin.image, width: size, height: size, preserveAspectRatio: "none", filter: `url(#${id}-tint)`}));
                } else {
                    pattern.append(node("path", {d: skin.d, fill: skin.color, transform: `scale(${scale})`}));
                }
                defs.append(pattern);
                ids.set(region.fill_nation, id);
            }
            group.append(node("path", {d: region.path, "fill-rule": "evenodd", fill: `url(#${id})`, class: "map-skin",
                "data-skin-region": region.id, "data-skin": skin.key || ""}));
        }
        return group;
    }
    // The colour matrix that multiplies a grey picture with a #rrggbb colour (white becomes the colour).
    function tint(color) {
        let value = String(color || "").trim().replace(/^#/, "");
        if (/^[0-9a-f]{3}$/i.test(value)) value = value.split("").map(character => character + character).join("");
        if (!/^[0-9a-f]{6}$/i.test(value)) value = "698d78";
        const [red, green, blue] = [0, 2, 4].map(index => (parseInt(value.slice(index, index + 2), 16) / 255).toFixed(4));
        return {key: value.toLowerCase(), matrix: `${red} 0 0 0 0 0 ${green} 0 0 0 0 0 ${blue} 0 0 0 0 0 1 0`};
    }
    // The two pictures of a drawing in a country colour, centred on 0,0 in a ``box`` of map units, or null without art.
    function pictures(defs, art, color, prefix, box) {
        if (!defs || !art?.tone || !art?.fixed) return null;
        const colour = tint(color), id = `${prefix}-tint-${colour.key}`;
        if (!defs.querySelector(`#${id}`)) {
            const filter = node("filter", {id, x: 0, y: 0, width: 1, height: 1, "color-interpolation-filters": "sRGB"});
            filter.append(node("feColorMatrix", {type: "matrix", values: colour.matrix}));
            defs.append(filter);
        }
        const place = {x: -box / 2, y: -box / 2, width: box, height: box, preserveAspectRatio: "xMidYMid meet"};
        return [node("image", {...place, href: art.tone, filter: `url(#${id})`}), node("image", {...place, href: art.fixed})];
    }
    // A drawn unit in a 24 x 24 box (the template square), or null without art.
    function unit(defs, skin, type, color, prefix, box = 24) {
        const drawn = pictures(defs, skin?.[type === "Fleet" ? "fleet" : "army"], color, prefix, box);
        if (!drawn) return null;
        const group = node("g", {class: "map-unit-art", "pointer-events": "none", "data-unit-art": skin.key || ""});
        group.append(...drawn);
        return group;
    }
    // A drawn supply centre marker, or null without art. The template square is 32 units here, so the
    // green ring in it (radius 96 of 256 px) is as large as the usual ring (radius 12 units).
    function centre(defs, skin, color, prefix) {
        const drawn = pictures(defs, skin, color, prefix, 32);
        if (!drawn) return null;
        const group = node("g", {class: "map-sc-art", "pointer-events": "none", "data-sc-art": skin.key || ""});
        group.append(...drawn);
        return group;
    }
    window.mapSkins = {layer, unit, centre};
})();
