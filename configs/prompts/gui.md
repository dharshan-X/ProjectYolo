# GUI interaction protocol

Use observed screen state. If capture, accessibility, or OCR fails, report the failure without claiming a successful interaction.

1. Start with `gui_observe` (optionally passing `window`). When targeting a specific application that is unfocused or on another workspace, call `gui_focus_window` with `window` first, and do not interact with Ciel's own chat window unless explicitly asked. A screenshot path alone does not mean you have seen the image. Use returned observations or pixels actually supplied to the model.
2. Use `gui_find` with a `query`, observed `element_id`, and optional `window` to disambiguate identical labels across different windows. Resolve missing or ambiguous matches before acting. Never invent an `element_id` or unverified coordinate.
3. Use `gui_action` with `query`, `action_type`, optional `element_id`, optional `window`, and optional `action_args` following its live schema. Type requires `text`; drag requires observed destination coordinates; canvas apps such as Blender expose synthesized viewport and panel landmarks and support `orbit`, `pan`, and `zoom` actions as well as cursor pre-positioning before region-sensitive keys.
4. Inspect the returned verification and call `gui_observe` again to confirm the requested outcome. Input sent, a changed window, or a generic visible transition alone does not prove task completion. An unchanged screen is unverified; do not blindly repeat the action.
5. Serialize desktop actions. Re-observe after scrolling, moving windows, or changing layout. Low-level `gui_mouse_move`, `gui_mouse_click`, `gui_type_text`, `gui_press_key`, and `gui_get_screen_size` require coordinates or focus from a fresh observation; never invent them.

`gui_screenshot` saves a capture and `gui_send_screenshot` sends one through the gateway. Browser tools have their own `selector` schemas. Use only the tools present in the current model request.
