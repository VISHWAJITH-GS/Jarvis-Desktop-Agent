"""
actions/target_resolver.py — Intelligent Hybrid Target Resolver.

Combines Semantic Windows UI Automation with Gemini Visual Grounding:
  1. Priority 1: Semantic UI Automation (UIA) tree matching (Invoke/Select/Toggle/Focus patterns).
  2. Visual grounding for unavailable or custom-rendered controls. Reject duplicates.
  3. Spatial & Relative Reference parsing ("button on the left", "field below username", etc.).
  4. Cursor-centric resolution ("Click here") via point-in-element and localized crop analysis.
  5. Multi-monitor physical coordinate validation and bounds checking.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from actions import windows_uia
from actions.display_manager import DisplayError, get_display_manager, rectangle
from actions.ui_tree_manager import UIElementNode, get_ui_tree_manager
from actions.visual_grounding import GroundedTarget, get_visual_grounding

logger = logging.getLogger(__name__)


@dataclass
class ResolvedTarget:
    target_name: str
    resolution_type: str  # "uia_pattern" | "uia_coordinate" | "visual_grounding" | "cursor_point"
    desktop_x: int
    desktop_y: int
    bounding_box: Dict[str, int]
    confidence: float
    uia_node: Optional[UIElementNode] = None
    grounded_target: Optional[GroundedTarget] = None
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "target_name": self.target_name,
            "resolution_type": self.resolution_type,
            "desktop_x": self.desktop_x,
            "desktop_y": self.desktop_y,
            "bounding_box": self.bounding_box,
            "confidence": self.confidence,
            "notes": self.notes,
        }


class TargetResolver:
    """Authoritative target resolver prioritizing semantic UIA and verified visual fallback."""

    def __init__(self):
        self.display_manager = get_display_manager()
        self.ui_tree_manager = get_ui_tree_manager()
        self.visual_grounding = get_visual_grounding()

    def pointer_target(
        self,
        query,
        control_type=None,
        automation_id=None,
        *,
        visual=True,
        parent_name=None,
        prefer_visual=False,
        threshold=0.85,
    ):
        """Only unique, exact UIA matches are safe to center. Never choose the first duplicate."""
        if not isinstance(query, str) or not query.strip():
            raise DisplayError("missing_target")
        query = query.strip()
        if not prefer_visual and windows_uia.is_available():
            label = query
            role = control_type
            result = windows_uia.find_element(
                query, control_type=control_type, automation_id=automation_id, parent_container=parent_name, exact=True
            )
            if (result.get("status") == "failed" and not automation_id and not parent_name
                    and (not control_type or control_type.casefold() == "button")):
                button = re.fullmatch(r"(?:the\s+)?(.+?)\s+button[.]?", query, re.I)
                if button or control_type or len(query.split()) == 1:
                    label = (button.group(1) if button else query).strip(" \"'“”")
                    role = "Button"
                    if label:
                        result = windows_uia.find_named_button(label)
            if (
                result.get("status") == "failed"
                and not automation_id
                and not parent_name
                and re.search(r"\b(?:brave|chrome|edge|browser)\s+(?:browser\s+)?settings\b", query, re.I)
            ):
                for alias in ("Settings", "Customize and control Brave", "Customize and control Google Chrome", "Settings and more"):
                    cand = windows_uia.find_element(alias, control_type=control_type, exact=True)
                    if cand.get("status") == "success":
                        label = alias
                        role = control_type
                        result = cand
                        break
            if result.get("status") == "ambiguous" or result.get("disambiguated"):
                raise DisplayError("ambiguous_target")
            if result.get("status") == "success":
                info = result["match"]
                if (
                    info["name"].strip().casefold() != label.casefold()
                    or (role and info["control_type"].casefold() != role.casefold())
                    or (automation_id and info["automation_id"] != automation_id)
                ):
                    raise DisplayError("target_mismatch")
                if not info.get("visible") or not info.get("enabled"):
                    raise DisplayError("target_unavailable")
                left, t, r, b = rectangle(info["bounding_rectangle"])
                return ((left + r) // 2, (t + b) // 2), info, None
        if not visual or automation_id or parent_name:
            raise DisplayError("target_not_found")
        hint = self._extract_spatial_hint(query)
        matches = self.visual_grounding.ground_element(query, context_hint=hint or "")
        if len(matches) > 1:
            raise DisplayError("ambiguous_target")
        if not matches or not threshold <= matches[0].confidence <= 1:
            raise DisplayError("target_not_found")
        match = matches[0]
        if not match.frame_id:
            raise DisplayError("stale_frame")
        if control_type and match.control_type.casefold() != control_type.casefold():
            raise DisplayError("target_mismatch")
        return match.center_point(), None, match

    def resolve_target(
        self,
        query: str,
        control_type: Optional[str] = None,
        automation_id: Optional[str] = None,
        parent_name: Optional[str] = None,
        prefer_visual: bool = False,
        confidence_threshold: float = 0.65,
    ) -> Tuple[Optional[ResolvedTarget], str]:
        """
        Resolve a natural language element query into an actionable desktop target.
        """
        try:
            point, info, match = self.pointer_target(
                query,
                control_type,
                automation_id,
                parent_name=parent_name,
                prefer_visual=prefer_visual,
                threshold=confidence_threshold,
            )
            bounds = info["bounding_rectangle"] if info else match.approximate_bounds
            if not windows_uia.validate_coordinates(*point, bounds)[2]:
                raise DisplayError("out_of_bounds")
            node = None
            if info and info.get("_wrapper"):
                node = self.ui_tree_manager.node_from_wrapper(info["_wrapper"])
            if match:
                dm = self.display_manager
                frame = dm.frame(match.frame_id, dm.get_monitors(), dm.focus())
                frame.desktop_to_image(*point)
            method = "uia_pattern" if node and node.supported_patterns else "uia_coordinate"
            return ResolvedTarget(
                target_name=info["name"] if info else match.target,
                resolution_type=method if info else "visual_grounding",
                desktop_x=point[0],
                desktop_y=point[1],
                bounding_box=bounds,
                confidence=0.98 if info else match.confidence,
                uia_node=node,
                grounded_target=match,
            ), "Success"
        except DisplayError as exc:
            return None, exc.code
        except Exception:
            logger.warning("Target resolution failed")
            return None, "target_unavailable"

    def resolve_cursor_position(self) -> ResolvedTarget:
        """
        Special resolution for 'Click here' / cursor-targeted interactions:
          1. Capture current cursor coordinates.
          2. Inspect UI Automation element directly under cursor.
          3. If UIA cannot identify it, capture localized screenshot crop and inspect.
        """
        cur_x, cur_y = self.display_manager.get_cursor_position()

        # Step 2: UIA element under cursor
        uia_node = None
        point_elem = windows_uia.find_element_at_point(cur_x, cur_y)
        if point_elem and point_elem.get("element"):
            uia_node = self.ui_tree_manager.node_from_wrapper(point_elem["element"])

        if uia_node and (uia_node.name or uia_node.control_type):
            return ResolvedTarget(
                target_name=uia_node.name or f"{uia_node.control_type} at cursor",
                resolution_type="cursor_point",
                desktop_x=cur_x,
                desktop_y=cur_y,
                bounding_box=uia_node.bounding_rectangle,
                confidence=0.99,
                uia_node=uia_node,
                notes=f"Identified control under cursor via UIA: [{uia_node.control_type}] '{uia_node.name}'",
            )

        # Step 3: Localized visual inspection around cursor
        crop_desc = self.visual_grounding.inspect_visual_crop(cur_x, cur_y)

        return ResolvedTarget(
            target_name=f"Point at ({cur_x}, {cur_y})",
            resolution_type="cursor_point",
            desktop_x=cur_x,
            desktop_y=cur_y,
            bounding_box={"left": cur_x - 10, "top": cur_y - 10, "width": 20, "height": 20},
            confidence=0.85,
            notes=f"Visual crop under cursor: {crop_desc}",
        )

    def _extract_spatial_hint(self, query: str) -> Optional[str]:
        q = query.lower()
        hints = [
            ("bottom-right", "bottom_right"),
            ("bottom right", "bottom_right"),
            ("top-right", "top_right"),
            ("top right", "top_right"),
            ("top-left", "top_left"),
            ("top left", "top_left"),
            ("bottom-left", "bottom_left"),
            ("bottom left", "bottom_left"),
            ("on the left", "left"),
            ("to the left", "left"),
            ("on the right", "right"),
            ("to the right", "right"),
            ("at the top", "top"),
            ("at the bottom", "bottom"),
            ("in the center", "center"),
        ]
        for phrase, tag in hints:
            if phrase in q:
                return tag
        return None


_DEFAULT_TARGET_RESOLVER: Optional[TargetResolver] = None


def get_target_resolver() -> TargetResolver:
    global _DEFAULT_TARGET_RESOLVER
    if _DEFAULT_TARGET_RESOLVER is None:
        _DEFAULT_TARGET_RESOLVER = TargetResolver()
    return _DEFAULT_TARGET_RESOLVER
