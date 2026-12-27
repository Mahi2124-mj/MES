// ZoneSelect.jsx — 25-Dec-2026 (operator: "zone id login me zone auto select hona chahiye na, single zone hai
// toh select karne ka option nahi ana chahiye; jahaan bhi zone ka drop down hai wahaan check kar lena").
//
// A drop-in for a zone <select> (same props, same <option> children).  When its list holds ONE zone — a zone
// login (ss / rc / lp / sa / ywd) only ever gets its own — that zone is picked automatically (onChange is
// called once with it, like a real pick) and shown fixed: same box, no arrow, cannot be opened.  Two or more
// zones: the ordinary dropdown, unchanged.
//   allValue — the value of the page's "All zones" option ("" by default; "__all", "ALL", 0 on some pages).
//              Options with that value or "" (placeholders like "Select zone") are not counted as zones.
//   as       — a page's own select component (AdminPanel's <Select>); default the plain <select>.
//   auto     — false = always the ordinary dropdown (a form where "not set" is a real answer).
import { Children, cloneElement, createElement, isValidElement, useEffect, useRef } from "react";

function collectOptions(children, out) {
  Children.forEach(children, (c) => {
    if (!isValidElement(c)) return;
    if (c.type === "option") out.push(c);
    else if (c.props && c.props.children != null) collectOptions(c.props.children, out);   // optgroup / fragment
  });
  return out;
}

export default function ZoneSelect({ value, onChange, allValue = "", as: As = "select", auto = true, children, style, ...rest }) {
  const zones = collectOptions(children, []).filter((o) => {
    const v = String(o.props.value ?? "");
    return v !== "" && v !== String(allValue);
  });
  const only = auto && zones.length === 1 ? zones[0] : null;
  const ov = only ? String(only.props.value) : null;
  const cb = useRef(onChange);
  useEffect(() => { cb.current = onChange; });
  useEffect(() => {
    if (ov != null && String(value ?? "") !== ov && cb.current)
      cb.current({ target: { value: ov }, currentTarget: { value: ov } });
  }, [ov, value]);

  if (only) {
    return createElement(As, {
      ...rest, value: ov, onChange: () => {}, tabIndex: -1, "aria-readonly": "true", "data-zone-fixed": "",
      style: { ...style, appearance: "none", WebkitAppearance: "none", MozAppearance: "none",
               backgroundImage: "none", pointerEvents: "none", cursor: "default" },
    }, cloneElement(only, { key: ov }));
  }
  return createElement(As, { ...rest, value, onChange, style }, children);
}
