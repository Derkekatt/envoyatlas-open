package bridge

import (
	"encoding/json"
	"math"
	"strings"
	"testing"
)

// Red has armies in a and b, Blue one army in c. All three border each other.
func simulateFixture(t *testing.T) ([]byte, []byte, Position) {
	t.Helper()
	army := []string{"army"}
	board := MapDefinition{SchemaVersion: 1, ID: "simulate-map", Version: 1,
		Regions:     []Region{{ID: "a", Terrain: "land", SupplyCenter: true}, {ID: "b", Terrain: "land"}, {ID: "c", Terrain: "land", SupplyCenter: true}, {ID: "d", Terrain: "land"}},
		Connections: []Connection{{From: "a", To: "b", Modes: army}, {From: "a", To: "c", Modes: army}, {From: "b", To: "c", Modes: army}, {From: "c", To: "d", Modes: army}}}
	setup := SetupDefinition{ID: "simulate-setup", MapID: board.ID, MapVersion: 1, Nations: []string{"Red", "Blue"}, Homes: map[string][]string{"Red": {"a"}, "Blue": {"c"}}}
	raw, _ := json.Marshal(board)
	seed, _ := json.Marshal(setup)
	return raw, seed, Position{Phase: Phase{Year: 1901, Season: "Fall", Type: "Movement"},
		Units:         map[string]Unit{"a": {Nation: "Red", Type: "Army"}, "b": {Nation: "Red", Type: "Army"}, "c": {Nation: "Blue", Type: "Army"}},
		SupplyCenters: map[string]string{"a": "Red", "c": "Blue"}}
}

func simulateRequest() Simulation {
	return Simulation{
		Nations: []string{"Red", "Blue"},
		Plans: [][][]Order{
			{
				{{Kind: "hold", From: "a"}, {Kind: "hold", From: "b"}},
				{{Kind: "move", From: "a", To: "c"}, {Kind: "support_move", From: "b", SupportedFrom: "a", To: "c"}},
			},
			{{{Kind: "hold", From: "c"}}, {}},
		},
		Samples:        [][]int{{0, 0}, {1, 0}, {0, 0}, {1, 1}},
		Values:         []map[string]float64{{"Army|a": 1, "Army|b": 2, "Army|c": 4}, {"Army|c": 8}},
		Influence:      map[string]map[string]float64{"Army|a": {"a": 2}, "Army|c": {"c": 2}},
		OwnerInfluence: 1, CenterValue: 10, Settles: true, OwnDislodged: -5, OthersDislodged: 0.5,
	}
}

func TestSimulateScoresEveryAttemptFromTheSamePosition(t *testing.T) {
	board, setup, position := simulateFixture(t)
	result, err := Simulate(board, setup, Request{Position: &position}, simulateRequest())
	if err != nil {
		t.Fatal(err)
	}
	// Everyone holds: Red is worth 1+2 and one sure centre, Blue 8 and one.
	// The supported attack: Red stands in b and c (2+4), still owns a and
	// takes c this autumn. Blue loses its only unit and has nothing left.
	want := [][]float64{{13, 18}, {26.5, -5}, {13, 18}, {26.5, -5}}
	for attempt, row := range want {
		for nation, score := range row {
			if math.Abs(result.Scores[attempt][nation]-score) > 1e-9 {
				t.Fatalf("attempt %d: got %v, want %v", attempt, result.Scores[attempt], row)
			}
		}
	}
	if len(position.Units) != 3 || position.Units["c"].Nation != "Blue" {
		t.Fatalf("the position was changed: %+v", position.Units)
	}
}

func TestSimulateSharesAContestedCentreAndIllegalOrdersHold(t *testing.T) {
	board, setup, position := simulateFixture(t)
	request := simulateRequest()
	request.Settles = false
	request.Influence = map[string]map[string]float64{"Army|a": {"c": 1}, "Army|c": {"c": 2}}
	request.Plans[0][0] = []Order{{Kind: "move", From: "b", To: "d"}} // not adjacent
	request.Samples = [][]int{{0, 0}}
	result, err := Simulate(board, setup, Request{Position: &position}, request)
	if err != nil {
		t.Fatal(err)
	}
	// c: Red 1 against Blue 2 with one more for owning it, so 1:9.
	if got := result.Scores[0]; math.Abs(got[0]-(3+10+1)) > 1e-9 || math.Abs(got[1]-(8+9)) > 1e-9 {
		t.Fatalf("wrong shares: %v", got)
	}
}

func TestSimulateRejectsWrongInput(t *testing.T) {
	board, setup, position := simulateFixture(t)
	retreat := position
	retreat.Phase.Type = "Retreat"
	cases := map[string]struct {
		position *Position
		change   func(*Simulation)
	}{
		"bevegelsesfase":   {&retreat, func(*Simulation) {}},
		"for hvert land":   {&position, func(s *Simulation) { s.Values = s.Values[:1] }},
		"én plan per land": {&position, func(s *Simulation) { s.Samples = [][]int{{0}} }},
		"ukjent plan":      {&position, func(s *Simulation) { s.Samples = [][]int{{0, 2}} }},
		"høyst":            {&position, func(s *Simulation) { s.Samples = make([][]int, maxSamples+1) }},
		"landet ikke har":  {&position, func(s *Simulation) { s.Plans[1][0] = []Order{{Kind: "hold", From: "a"}} }},
	}
	for message, test := range cases {
		request := simulateRequest()
		test.change(&request)
		if _, err := Simulate(board, setup, Request{Position: test.position}, request); err == nil || !strings.Contains(err.Error(), message) {
			t.Errorf("want an error with %q, got %v", message, err)
		}
	}
}
