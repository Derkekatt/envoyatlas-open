package bridge

import (
	"encoding/json"
	"testing"
)

func TestBatchCandidateValidationKeepsInputOrderWithoutResolving(t *testing.T) {
	board, setup, position := convoyFixture(t)
	result, err := Validate(board, setup, Request{Position: &position, Orders: []Order{
		{Kind: "hold", From: "a"},
		{Kind: "move", From: "a", To: "s"},
		{Kind: "move_via_convoy", From: "a", To: "c"},
	}})
	if err != nil {
		t.Fatal(err)
	}
	if len(result.OrderValidations) != 3 || result.OrderValidations[0] != "OK" || result.OrderValidations[1] == "OK" || result.OrderValidations[2] != "OK" {
		t.Fatalf("each candidate needs an independent result: %+v", result.OrderValidations)
	}
	if result.Phase != position.Phase || result.Units["a"].Type != "Army" || result.Units["s"].Type != "Fleet" {
		t.Fatal("candidate validation changed the public position")
	}
}

func supportConvoyFixture(t *testing.T, alternate, direct bool) ([]byte, []byte, Position) {
	t.Helper()
	board, setup, position := convoyFixture(t)
	var definition MapDefinition
	if err := json.Unmarshal(board, &definition); err != nil {
		t.Fatal(err)
	}
	definition.Regions = append(definition.Regions, Region{ID: "b", Terrain: "land"})
	definition.Connections = append(definition.Connections, Connection{From: "c", To: "b", Modes: []string{"army"}})
	if alternate {
		definition.Connections = append(definition.Connections,
			Connection{From: "a", To: "t", Modes: []string{"fleet"}},
			Connection{From: "c", To: "t", Modes: []string{"fleet"}})
		position.Units["t"] = Unit{Nation: "Blue", Type: "Fleet"}
	}
	if direct {
		definition.Connections = append(definition.Connections, Connection{From: "a", To: "c", Modes: []string{"army"}})
	}
	board, err := json.Marshal(definition)
	if err != nil {
		t.Fatal(err)
	}
	return board, setup, position
}

func TestSupportingFleetCannotBeTheOnlyPossibleConvoyCarrier(t *testing.T) {
	board, setup, position := supportConvoyFixture(t, false, false)
	order := Order{Kind: "support_move", From: "s", SupportedFrom: "a", To: "c"}
	checked, err := Validate(board, setup, Request{Position: &position, Orders: []Order{order}})
	if err != nil {
		t.Fatal(err)
	}
	if checked.OrderValidations[0] == "OK" {
		t.Fatal("a fleet cannot support an army whose only possible convoy needs that same fleet")
	}
	resolved, err := Resolve(board, setup, Request{Position: &position, Orders: []Order{
		{Kind: "move_via_convoy", From: "a", To: "c"}, order,
	}})
	if err != nil {
		t.Fatal(err)
	}
	if resolved.Resolutions["s"] == "OK" || resolved.Units["a"].Type != "Army" {
		t.Fatalf("resolve and candidate validation must reject the same impossible support: %+v", resolved)
	}
}

func TestOtherPublicConvoyFleetMakesSupportPossibleWithoutKnowingOrders(t *testing.T) {
	board, setup, position := supportConvoyFixture(t, true, false)
	order := Order{Kind: "support_move", From: "s", SupportedFrom: "a", To: "c"}
	// No convoy order is supplied: legality depends on public fleets, not on
	// whether another player has secretly agreed to convoy the army.
	checked, err := Validate(board, setup, Request{Position: &position, Orders: []Order{order}})
	if err != nil {
		t.Fatal(err)
	}
	if checked.OrderValidations[0] != "OK" {
		t.Fatalf("public alternate convoy path must allow support: %+v", checked)
	}
	position.Units["c"] = Unit{Nation: "Blue", Type: "Army"}
	resolved, err := Resolve(board, setup, Request{Position: &position, Orders: []Order{
		{Kind: "move_via_convoy", From: "a", To: "c"}, order,
		{Kind: "convoy", From: "t", SupportedFrom: "a", To: "c"},
	}})
	if err != nil {
		t.Fatal(err)
	}
	if resolved.Units["c"].Nation != "Red" || resolved.Dislodged["c"].Nation != "Blue" || resolved.Resolutions["s"] != "OK" {
		t.Fatalf("support plus a different convoy fleet must actually dislodge the defender: %+v", resolved)
	}
}

func TestSupportingFleetDoesNotPreventADirectArmyMove(t *testing.T) {
	board, setup, position := supportConvoyFixture(t, false, true)
	position.Units["c"] = Unit{Nation: "Blue", Type: "Army"}
	orders := []Order{{Kind: "move", From: "a", To: "c"}, {Kind: "support_move", From: "s", SupportedFrom: "a", To: "c"}}
	checked, err := Validate(board, setup, Request{Position: &position, Orders: orders})
	if err != nil {
		t.Fatal(err)
	}
	if checked.Validations["s"] != "OK" {
		t.Fatal("an existing direct land edge must not require an extra convoy fleet")
	}
	resolved, err := Resolve(board, setup, Request{Position: &position, Orders: orders})
	if err != nil {
		t.Fatal(err)
	}
	if resolved.Units["c"].Nation != "Red" || resolved.Resolutions["s"] != "OK" {
		t.Fatalf("direct supported attack failed: %+v", resolved)
	}
}
