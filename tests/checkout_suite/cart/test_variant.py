import sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from htmlnodes import html_to_nodes  # noqa: E402
from checkout.variant import choose_variants, find_option_groups, find_steppers, verify_selection  # noqa: E402

SIZE_CHIPS = '<div class="sz"><span>Size</span><button aria-pressed="false">S</button><button aria-pressed="true">M</button><button aria-pressed="false">L</button><button aria-pressed="false" disabled>XL</button></div>'
SWATCH = '<div role="radiogroup" aria-label="Colour"><div role="radio" aria-checked="true" aria-label="Black">Black</div><div role="radio" aria-checked="false">Red</div><div role="radio" aria-checked="false">Navy Blue</div></div>'
CUT = '<fieldset><legend>Cut type</legend><label><input type="radio" name="cut" value="c"> Curry cut</label><label><input type="radio" name="cut" value="b"> Boneless</label></fieldset>'
WEIGHT = '<label for="w">Net weight</label><select id="w"><option>250 g – ₹199</option><option>500 g – ₹379</option></select>'
LIST_NOARIA = '<div><h4>Weight</h4><ul><li>250 g</li><li class="selected">500 g</li><li>1 kg</li></ul></div>'
BARE_LIST = '<ul><li>S</li><li>M</li><li>L</li><li>XL</li></ul>'


def g(html):
    return find_option_groups(html_to_nodes(html))


class Detect(unittest.TestCase):
    def test_chips(self):
        gs = g(SIZE_CHIPS)
        self.assertEqual(len(gs), 1)
        self.assertEqual(gs[0].dimension, "size")
        self.assertEqual([o.label for o in gs[0].options], ["S", "M", "L", "XL"])
        self.assertEqual([o.selected for o in gs[0].options], [False, True, False, False])
        self.assertTrue(gs[0].options[3].disabled)

    def test_aria_swatches(self):
        gs = g(SWATCH)
        self.assertEqual(gs[0].dimension, "colour")
        self.assertTrue(gs[0].options[0].selected)

    def test_radio_inputs_in_labels(self):
        gs = g(CUT)
        self.assertEqual((gs[0].dimension, gs[0].kind, [o.label for o in gs[0].options]), ("cut", "radio", ["Curry cut", "Boneless"]))

    def test_select_and_weight(self):
        gs = g(WEIGHT)
        self.assertEqual((gs[0].kind, gs[0].dimension), ("select", "weight"))

    def test_unlabelled_state_by_class(self):
        gs = g(LIST_NOARIA)
        self.assertEqual(gs[0].dimension, "weight")
        self.assertEqual([o.selected for o in gs[0].options], [None, True, None])

    def test_bare_list_recognised_by_vocabulary(self):
        gs = g(BARE_LIST)
        self.assertEqual(gs[0].dimension, "size")

    def test_not_a_variant_group(self):
        self.assertEqual(g("<ul><li>Home</li><li>About us today</li></ul>"), [])

    def test_stepper(self):
        ns = html_to_nodes('<div class="stepper"><button aria-label="Decrease quantity">-</button><span>2</span><button aria-label="Increase quantity">+</button></div>')
        st = find_steppers(ns)
        self.assertEqual((len(st), st[0].value), (1, 2))


class Choose(unittest.TestCase):
    def test_choose_by_label_not_position(self):
        gs = g(SIZE_CHIPS)
        p = choose_variants(gs, {"size": "L"})
        self.assertEqual(p.status, "ready")
        self.assertEqual(p.steps[0].option_label, "L")
        self.assertFalse(p.steps[0].already_selected)

    def test_already_selected_noted(self):
        p = choose_variants(g(SIZE_CHIPS), {"size": "m"})
        self.assertTrue(p.steps[0].already_selected)

    def test_size_synonyms(self):
        self.assertEqual(choose_variants(g(SIZE_CHIPS), {"size": "Medium"}).steps[0].option_label, "M")
        self.assertEqual(choose_variants(g(SIZE_CHIPS), {"size": "small"}).steps[0].option_label, "S")

    def test_colour_hinglish_and_partial(self):
        gs = g(SWATCH)
        self.assertEqual(choose_variants(gs, {"colour": "neela"}).steps[0].option_label, "Navy Blue")  # neela = blue
        self.assertEqual(choose_variants(gs, {"color": "red"}).steps[0].option_label, "Red")
        self.assertEqual(choose_variants(gs, {"colour": "लाल"}).steps[0].option_label, "Red")
        self.assertEqual(choose_variants(gs, {"colour": "blue"}).steps[0].option_label, "Navy Blue")

    def test_unavailable_asks(self):
        p = choose_variants(g(SIZE_CHIPS), {"size": "XL"})
        self.assertEqual((p.status, p.ask.reason), ("ask_user", "unavailable"))

    def test_missing_option_asks_with_choices(self):
        p = choose_variants(g(SIZE_CHIPS), {"size": "XXL"})
        self.assertEqual((p.status, p.ask.reason), ("ask_user", "option_missing"))
        self.assertTrue(p.ask.options)

    def test_weight_equivalence(self):
        p = choose_variants(g(WEIGHT), {"weight": "0.5 kg"})
        self.assertIn("500", p.steps[0].option_label)
        p2 = choose_variants(g(LIST_NOARIA), {"weight": "1000 g"})
        self.assertEqual(p2.steps[0].option_label, "1 kg")

    def test_unrequested_cut_asks_even_without_default(self):
        p = choose_variants(g(CUT + WEIGHT), {"weight": "500 g"})
        self.assertEqual((p.status, p.ask.reason), ("ask_user", "unrequested_option"))
        self.assertEqual([o.label for o in p.ask.options], ["Curry cut", "Boneless"])

    def test_requested_cut_ready(self):
        p = choose_variants(g(CUT + WEIGHT), {"weight": "500 g", "cut": "boneless"})
        self.assertEqual(p.status, "ready")
        self.assertEqual(len(p.steps), 2)

    def test_unrequested_size_with_default_is_accepted_and_noted(self):
        p = choose_variants(g(SIZE_CHIPS), {})
        self.assertEqual((p.status, p.defaults), ("ready", ("size",)))

    def test_cut_preselected_still_asks(self):
        html = CUT.replace('value="c"', 'value="c" checked')
        p = choose_variants(g(html), {})
        self.assertEqual(p.status, "ask_user")

    def test_unlabelled_group_matched_by_value(self):
        p = choose_variants(g(BARE_LIST), {"size": "L"})
        self.assertEqual(p.steps[0].option_label, "L")

    def test_addon_checkboxes_not_required_but_reported(self):
        html = '<fieldset><legend>Add-ons</legend><label><input type="checkbox" name="a" checked> Extra cheese</label><label><input type="checkbox" name="b"> Gift wrap</label></fieldset>'
        p = choose_variants(g(html), {})
        self.assertEqual(p.status, "ready")
        self.assertEqual(len(p.preselected_unrequested), 1)

    def test_substitution_preference_asks(self):
        html = '<fieldset><legend>If an item is unavailable</legend><label><input type="radio" name="s"> Replace with similar</label><label><input type="radio" name="s"> Remove item</label></fieldset>'
        p = choose_variants(g(html), {})
        self.assertEqual(p.status, "ask_user")


class Verify(unittest.TestCase):
    def test_verified_by_selected_state(self):
        plan = choose_variants(g(SIZE_CHIPS), {"size": "L"})
        after = SIZE_CHIPS.replace('aria-pressed="true">M', 'aria-pressed="false">M').replace('aria-pressed="false">L', 'aria-pressed="true">L')
        self.assertTrue(verify_selection(g(after), plan).ok)

    def test_click_that_did_nothing_is_a_mismatch(self):
        plan = choose_variants(g(SIZE_CHIPS), {"size": "L"})
        r = verify_selection(g(SIZE_CHIPS), plan)  # still M
        self.assertFalse(r.ok)
        self.assertTrue(r.mismatches)

    def test_two_selected_is_a_mismatch(self):
        plan = choose_variants(g(SIZE_CHIPS), {"size": "L"})
        after = SIZE_CHIPS.replace('aria-pressed="false">L', 'aria-pressed="true">L')
        self.assertFalse(verify_selection(g(after), plan).ok)

    def test_no_state_signal_is_unverifiable_not_ok(self):
        plan = choose_variants(g(BARE_LIST), {"size": "L"})
        r = verify_selection(g(BARE_LIST), plan)
        self.assertFalse(r.ok)
        self.assertTrue(r.unverifiable)

    def test_select_verified_by_chosen_option(self):
        plan = choose_variants(g(WEIGHT), {"weight": "500 g"})
        after = WEIGHT.replace("<option>500", "<option selected>500")
        self.assertTrue(verify_selection(g(after), plan).ok)


if __name__ == "__main__":
    unittest.main()
