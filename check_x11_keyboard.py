"""Test X11 events with the real python-xlib encoder and no display server."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from Xlib import X, XK, display
from Xlib.xobject.drawable import Window
from x11_window import X11Window


class Keyboard(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.target = t = X11Window(23)
        t.w, t.h = 160, 90
        t.root = 1
        t.display = Mock(spec=display.Display)
        t.display.pending_events.return_value = 0
        t.window = Window(t.display, 23)
        t.window.get_geometry = Mock(return_value=SimpleNamespace(width=160, height=90))
        t.window.get_attributes = Mock(return_value=SimpleNamespace(map_state=X.IsViewable))
        t.window.send_event = Mock()
        self.layout = {
            ord("a"): [(38, 0)], ord("A"): [(38, 1)], ord("!"): [(10, 1)],
            XK.XK_Return: [(36, 0)], XK.XK_BackSpace: [(22, 0)], XK.XK_Left: [(113, 0)],
            ord("@"): [(24, 2)],
        }
        t.display.keysym_to_keycodes.side_effect = lambda sym: self.layout.get(sym, [])

    async def test_text_and_navigation_stay_on_target(self):
        await self.target.pipe("text 97 65 33 13 8")
        await self.target.pipe("key 37")
        calls = self.target.window.send_event.call_args_list
        expected = [(38,0), (38,X.ShiftMask), (10,X.ShiftMask), (36,0), (22,0), (113,0)]
        self.assertEqual(len(calls), 2 * len(expected))
        for i, call in enumerate(calls):
            event = call.args[0]
            self.assertEqual((event.detail, event.state), expected[i//2])
            self.assertEqual(event.type, X.KeyRelease if i%2 else X.KeyPress)
            self.assertEqual(event.window, self.target.window)
            self.assertEqual(call.kwargs["event_mask"], X.KeyReleaseMask if i%2 else X.KeyPressMask)
            self.assertIs(call.kwargs["propagate"], False)

    async def test_unknown_input_never_submits_partial_line(self):
        for command in ("key 123", "text 97 65536 13", "text 97 64 13", "text 27"):
            await self.target.pipe(command)
        self.target.window.send_event.assert_not_called()

    async def test_mapping_change_and_destroy(self):
        d = self.target.display
        d.pending_events.side_effect = [1, 0, 1]
        d.next_event.side_effect = [SimpleNamespace(type=X.MappingNotify), SimpleNamespace(type=X.DestroyNotify)]
        await self.target.pipe("check")
        d.refresh_keyboard_mapping.assert_called_once()
        with self.assertRaises(RuntimeError):
            await self.target.pipe("text 97")
        self.target.window.send_event.assert_not_called()


if __name__ == "__main__":
    unittest.main()
