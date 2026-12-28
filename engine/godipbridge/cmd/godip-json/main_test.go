package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	bridge "diplomacy-nettside/godipbridge"
)

func TestJSONRequestAndResultKeepRegionIDs(t *testing.T) {
	board, err := os.ReadFile(filepath.Join("..", "..", "testdata", "small", "map.json"))
	if err != nil {
		t.Fatal(err)
	}
	setup, err := os.ReadFile(filepath.Join("..", "..", "testdata", "small", "setup.json"))
	if err != nil {
		t.Fatal(err)
	}
	request := envelope{
		Map:   board,
		Setup: setup,
		Position: &bridge.Position{
			Phase: bridge.Phase{Year: 1901, Season: "Spring", Type: "Movement"},
			Units: map[string]bridge.Unit{"a": {Nation: "Red", Type: "Army"}},
		},
		Orders: []bridge.Order{{Kind: "move", From: "a", To: "b"}},
	}
	input, err := json.Marshal(request)
	if err != nil {
		t.Fatal(err)
	}
	var output bytes.Buffer
	if err := run(bytes.NewReader(input), &output); err != nil {
		t.Fatal(err)
	}
	var result bridge.Result
	if err := json.Unmarshal(output.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	if got := result.Position.Units["b"]; got != (bridge.Unit{Nation: "Red", Type: "Army"}) {
		t.Fatalf("JSON-resultatet beholdt ikke region-ID-en b: %+v", got)
	}
}

func TestInitializePreservesFirstPhaseAndStartsWithoutOrders(t *testing.T) {
	board, err := os.ReadFile(filepath.Join("..", "..", "testdata", "large", "map.json"))
	if err != nil {
		t.Fatal(err)
	}
	setup, err := os.ReadFile(filepath.Join("..", "..", "testdata", "large", "setup.json"))
	if err != nil {
		t.Fatal(err)
	}
	input, err := json.Marshal(envelope{Operation: "initialize", Map: board, Setup: setup})
	if err != nil {
		t.Fatal(err)
	}
	var output bytes.Buffer
	if err := run(bytes.NewReader(input), &output); err != nil {
		t.Fatal(err)
	}
	var result bridge.Result
	if err := json.Unmarshal(output.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	if result.Phase != (bridge.Phase{Year: 1901, Season: "Spring", Type: "Movement"}) {
		t.Fatalf("initialize avanserte fasen: %+v", result.Phase)
	}
	if len(result.Units) != 30 {
		t.Fatalf("mangler startenheter: %d", len(result.Units))
	}
}

func TestInitializeRejectsOrdersAndUnknownOperations(t *testing.T) {
	for _, request := range []string{
		`{"operation":"initialize","map":{},"setup":{},"orders":[{"kind":"hold","from":"a"}]}`,
		`{"operation":"anything","map":{},"setup":{}}`,
	} {
		if err := run(bytes.NewBufferString(request), &bytes.Buffer{}); err == nil {
			t.Fatal("ugyldig operation ble godtatt")
		}
	}
}
