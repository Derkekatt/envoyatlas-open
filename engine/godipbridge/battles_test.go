package bridge

import (
	"encoding/json"
	"fmt"
	"math/rand"
	"reflect"
	"sort"
	"strings"
	"testing"
)

// battleBoard: five land provinces in a row and in a ring, and a strait with
// two seas between the coasts "west" and "east".
//
//	a - b - c - d - e     a and c, b and d also border each other
//	west - strait - east  "north" borders the strait only
func battleBoard(t *testing.T) ([]byte, []byte) {
	t.Helper()
	army, fleet := []string{"army"}, []string{"fleet"}
	board := MapDefinition{SchemaVersion: 1, ID: "battle-map", Version: 1,
		Regions: []Region{{ID: "a", Terrain: "land"}, {ID: "b", Terrain: "land"}, {ID: "c", Terrain: "land"}, {ID: "d", Terrain: "land"}, {ID: "e", Terrain: "land", SupplyCenter: true},
			{ID: "west", Terrain: "coast", SupplyCenter: true}, {ID: "east", Terrain: "coast", SupplyCenter: true}, {ID: "strait", Terrain: "sea"}, {ID: "north", Terrain: "sea"}},
		Connections: []Connection{{From: "a", To: "b", Modes: army}, {From: "b", To: "c", Modes: army}, {From: "a", To: "c", Modes: army}, {From: "c", To: "d", Modes: army},
			{From: "b", To: "d", Modes: army}, {From: "d", To: "e", Modes: army}, {From: "e", To: "east", Modes: army},
			{From: "west", To: "strait", Modes: fleet}, {From: "east", To: "strait", Modes: fleet}, {From: "north", To: "strait", Modes: fleet}}}
	setup := SetupDefinition{ID: "battle-setup", MapID: board.ID, MapVersion: 1, Nations: []string{"Red", "Blue", "Gold"},
		Homes: map[string][]string{"Red": {"west"}, "Blue": {"east"}, "Gold": {"e"}}}
	raw, _ := json.Marshal(board)
	seed, _ := json.Marshal(setup)
	return raw, seed
}

type battleCase struct {
	t        *testing.T
	position Position
	orders   []Order
	winners  map[string]string
}

// units: "Red a" is a red army in a, "Red *strait" a red fleet.
func newBattleCase(t *testing.T, units ...string) *battleCase {
	position := Position{Phase: Phase{Year: 1901, Season: "Spring", Type: "Movement"}, Units: map[string]Unit{}, SupplyCenters: map[string]string{}}
	for _, text := range units {
		nation, place, _ := strings.Cut(text, " ")
		kind := "Army"
		if strings.HasPrefix(place, "*") {
			kind, place = "Fleet", place[1:]
		}
		position.Units[place] = Unit{Nation: nation, Type: kind}
	}
	return &battleCase{t: t, position: position, winners: map[string]string{}}
}

func (test *battleCase) move(from, to string) *battleCase {
	test.orders = append(test.orders, Order{Kind: "move", From: from, To: to})
	return test
}

func (test *battleCase) order(order Order) *battleCase {
	test.orders = append(test.orders, order)
	return test
}

func (test *battleCase) decide() BattleResult {
	test.t.Helper()
	board, setup := battleBoard(test.t)
	result, err := DecideBattles(board, setup, Request{Position: &test.position, Orders: test.orders}, BattleAnswers{Winners: test.winners})
	if err != nil {
		test.t.Fatal(err)
	}
	return result
}

// waits checks which battles are open now.
func (test *battleCase) waits(want ...string) BattleResult {
	test.t.Helper()
	result := test.decide()
	got := []string{}
	for _, battle := range result.Battles {
		if battle.Winner == nil {
			got = append(got, battle.ID)
		}
	}
	if !result.Waiting || !reflect.DeepEqual(got, want) {
		test.t.Fatalf("open battles: %v, want %v (waiting %v)", got, want, result.Waiting)
	}
	if result.Phase.Type != "Movement" || !reflect.DeepEqual(result.Units, test.position.Units) {
		test.t.Fatalf("the position changed while a battle was waiting: %+v", result.Position)
	}
	return result
}

// ends checks where the units stand, "" for a country without the unit.
func (test *battleCase) ends(want map[string]string) BattleResult {
	test.t.Helper()
	result := test.decide()
	got := map[string]string{}
	for place, unit := range result.Units {
		got[place] = unit.Nation
	}
	if result.Waiting || result.Phase.Type != "Retreat" || !reflect.DeepEqual(got, want) {
		test.t.Fatalf("units: %v, want %v (waiting %v, phase %v)", got, want, result.Waiting, result.Phase)
	}
	return result
}

func TestTheAnswerAndNotTheSupportsDecidesTheBattle(t *testing.T) {
	test := newBattleCase(t, "Red a", "Blue b", "Blue d").move("a", "b").
		order(Order{Kind: "support_hold", From: "d", Target: "b"})
	battle := test.waits("province:b").Battles[0]
	if battle.Usual != "b" || battle.Draw || len(battle.Sides) != 2 || battle.Sides[0].From != "a" || battle.Sides[0].To != "b" ||
		battle.Sides[1].From != "b" || battle.Sides[1].To != "" || !reflect.DeepEqual(battle.Sides[1].Supports, []Support{{From: "d", Unit: Unit{"Blue", "Army"}}}) {
		t.Fatalf("wrong description: %+v", battle)
	}
	test.winners["province:b"] = "a"
	won := test.ends(map[string]string{"b": "Red", "d": "Blue"})
	if won.Dislodged["b"].Nation != "Blue" || won.Dislodgers["a"] != "b" || won.Resolutions["a"] != "OK" || *won.Battles[0].Winner != "a" {
		t.Fatalf("the beaten unit must retreat: %+v", won)
	}
	test.winners["province:b"] = "b"
	kept := test.ends(map[string]string{"a": "Red", "b": "Blue", "d": "Blue"})
	if len(kept.Dislodged) != 0 || kept.Resolutions["a"] != "BattleLost:b" {
		t.Fatalf("the defender won: %+v", kept)
	}
}

func TestNobodyWinsAnEmptyProvinceAndItIsClosedForRetreats(t *testing.T) {
	// Red and Gold meet in c. Blue is driven out of b and could go to a, c or d.
	test := newBattleCase(t, "Red a", "Gold d", "Blue b", "Red c").move("a", "b").move("d", "e").move("c", "d")
	test.waits("province:b")
	test = newBattleCase(t, "Red a", "Gold d", "Blue b").move("a", "c").move("d", "c")
	battle := test.waits("province:c").Battles[0]
	if !battle.Draw || battle.Usual != "" || len(battle.Sides) != 2 {
		t.Fatalf("wrong description: %+v", battle)
	}
	test.winners["province:c"] = ""
	drawn := test.ends(map[string]string{"a": "Red", "b": "Blue", "d": "Gold"})
	if !drawn.Bounces["c"]["a"] || !drawn.Bounces["c"]["d"] || drawn.Resolutions["a"] != "BattleDrawn:c" {
		t.Fatalf("a standoff must close the province: %+v", drawn)
	}
	test.winners["province:c"] = "d"
	test.ends(map[string]string{"a": "Red", "b": "Blue", "c": "Gold"})
}

func TestUnitsThatMoveAgainstEachOtherMeetOnTheBorder(t *testing.T) {
	test := newBattleCase(t, "Red a", "Blue b").move("a", "b").move("b", "a")
	battle := test.waits("border:a:b").Battles[0]
	if !battle.Draw || !reflect.DeepEqual(battle.Places, []string{"a", "b"}) {
		t.Fatalf("wrong description: %+v", battle)
	}
	test.winners["border:a:b"] = "b"
	won := test.ends(map[string]string{"a": "Blue"})
	if won.Dislodged["a"].Nation != "Red" || len(won.Battles) != 1 {
		t.Fatalf("the winner takes the place without another battle: %+v", won)
	}
	test.winners["border:a:b"] = ""
	test.ends(map[string]string{"a": "Red", "b": "Blue"})

	// A third unit also wants b: the winner has to fight again.
	test = newBattleCase(t, "Red a", "Blue b", "Gold d").move("a", "b").move("b", "a").move("d", "b")
	test.waits("border:a:b")
	test.winners["border:a:b"] = "a"
	last := test.waits("province:b").Battles[1]
	if len(last.Sides) != 3 || last.Draw {
		t.Fatalf("the unit that lost on the border still stands there: %+v", last)
	}
	test.winners["province:b"] = "d"
	test.ends(map[string]string{"a": "Red", "b": "Gold"})
}

func TestUnitsOfOneCountryDoNotFightEachOther(t *testing.T) {
	newBattleCase(t, "Red a", "Red b").move("a", "b").move("b", "a").ends(map[string]string{"a": "Red", "b": "Red"})
	newBattleCase(t, "Red a", "Red b").move("a", "b").ends(map[string]string{"a": "Red", "b": "Red"})
	bounced := newBattleCase(t, "Red a", "Red d").move("a", "c").move("d", "c").ends(map[string]string{"a": "Red", "d": "Red"})
	if bounced.Resolutions["a"] != "ErrBounce:d" || !bounced.Bounces["c"]["a"] {
		t.Fatalf("two units of the same country stop each other: %+v", bounced)
	}
	newBattleCase(t, "Red a", "Red d", "Red b").move("a", "c").move("d", "c").
		order(Order{Kind: "support_move", From: "b", SupportedFrom: "a", To: "c"}).ends(map[string]string{"b": "Red", "c": "Red", "d": "Red"})
}

func TestTheBattleAtSeaDecidesWhetherTheArmyGetsAcross(t *testing.T) {
	test := newBattleCase(t, "Red west", "Red *strait", "Blue east", "Blue *north").
		order(Order{Kind: "move_via_convoy", From: "west", To: "east"}).
		order(Order{Kind: "convoy", From: "strait", SupportedFrom: "west", To: "east"}).move("north", "strait")
	test.waits("province:strait")
	test.winners["province:strait"] = "north"
	sunk := test.ends(map[string]string{"west": "Red", "strait": "Blue", "east": "Blue"})
	if sunk.Resolutions["west"] != "ErrMissingConvoyPath" || sunk.Resolutions["strait"] != "ErrConvoyDislodged:north" {
		t.Fatalf("the army must stay at home: %+v", sunk.Resolutions)
	}
	test.winners["province:strait"] = "strait"
	battle := test.waits("province:east").Battles[1]
	if !battle.Sides[0].Convoyed {
		t.Fatalf("the army arrives by sea: %+v", battle)
	}
	test.winners["province:east"] = "west"
	landed := test.ends(map[string]string{"north": "Blue", "strait": "Red", "east": "Red"})
	if landed.Dislodged["east"].Nation != "Blue" || len(landed.Dislodgers) != 0 {
		t.Fatalf("a landing does not close the province the army came from: %+v", landed)
	}
}

func TestTheUnitThatDidNotGetAwayDefendsItsPlace(t *testing.T) {
	test := newBattleCase(t, "Red a", "Blue b", "Gold d").move("a", "b").move("b", "d")
	test.waits("province:d")
	test.winners["province:d"] = "b"
	// Blue got away, so Red enters without a battle.
	test.ends(map[string]string{"b": "Red", "d": "Blue"})
	test.winners["province:d"] = "d"
	test.waits("province:b")
	test.winners["province:b"] = "a"
	test.ends(map[string]string{"b": "Red", "d": "Gold"})
}

func TestACircleMovesUnlessSomebodyElseWinsTheApproach(t *testing.T) {
	ring := func(more ...string) *battleCase {
		return newBattleCase(t, append([]string{"Red a", "Blue b", "Gold c"}, more...)...).move("a", "b").move("b", "c").move("c", "a")
	}
	ring().ends(map[string]string{"b": "Red", "c": "Blue", "a": "Gold"})
	test := ring("Red d").move("d", "c")
	battle := test.waits("approach:c").Battles[0]
	if !battle.Draw || len(battle.Sides) != 2 {
		t.Fatalf("the units that want c fight, not the one that leaves it: %+v", battle)
	}
	test.winners["approach:c"] = "b"
	test.ends(map[string]string{"b": "Red", "c": "Blue", "a": "Gold", "d": "Red"})
	test.winners["approach:c"] = "d"
	test.waits("province:b")
	test.winners["province:b"] = "b"
	test.waits("province:a")
	test.winners["province:a"] = "a"
	test.waits("province:c")
	test.winners["province:c"] = "d"
	test.ends(map[string]string{"a": "Red", "b": "Blue", "c": "Red"})
}

func TestBrokenSupportIsShownAndNotCounted(t *testing.T) {
	test := newBattleCase(t, "Red a", "Red c", "Blue b", "Gold d").move("a", "b").move("d", "c").
		order(Order{Kind: "support_move", From: "c", SupportedFrom: "a", To: "b"})
	result := test.waits("province:b", "province:c")
	if supports := result.Battles[0].Sides[0].Supports; len(supports) != 1 || !supports[0].Cut || result.Battles[0].Usual != "b" {
		t.Fatalf("the support is broken by the attack from d: %+v", result.Battles[0])
	}
	// An answer against the ordinary rules, then the rest by the rules.
	board, setup := battleBoard(t)
	mixed, err := DecideBattles(board, setup, Request{Position: &test.position, Orders: test.orders},
		BattleAnswers{Winners: map[string]string{"province:c": "d"}, Rest: true})
	if err != nil || mixed.Waiting || mixed.Units["c"].Nation != "Gold" || mixed.Units["b"].Nation != "Blue" {
		t.Fatalf("wrong mixed result: %v %+v", err, mixed)
	}
	for _, battle := range mixed.Battles {
		if battle.ByRules != (battle.ID != "province:c") {
			t.Fatalf("it must say who decided: %+v", battle)
		}
	}
}

func TestBattlesRejectWrongAnswers(t *testing.T) {
	board, setup := battleBoard(t)
	test := newBattleCase(t, "Red a", "Blue b").move("a", "b")
	retreat := test.position
	retreat.Phase.Type = "Retreat"
	cases := map[string]struct {
		position *Position
		orders   []Order
		winners  map[string]string
	}{
		"ukjent vinner":    {&test.position, test.orders, map[string]string{"province:b": "c"}},
		"ukjent vinner \"": {&test.position, test.orders, map[string]string{"province:b": ""}},
		"ikke finnes":      {&test.position, test.orders, map[string]string{"province:b": "a", "province:c": "a"}},
		"bevegelsesfase":   {&retreat, nil, nil},
		"én ordre":         {&test.position, append(test.orders[:1:1], test.orders[0]), nil},
		"ukjent ordretype": {&test.position, []Order{{Kind: "x", From: "a"}}, nil},
	}
	for message, wrong := range cases {
		_, err := DecideBattles(board, setup, Request{Position: wrong.position, Orders: wrong.orders}, BattleAnswers{Winners: wrong.winners})
		if err == nil || !strings.Contains(err.Error(), message) {
			t.Errorf("want an error with %q, got %v", message, err)
		}
	}
}

// Random boards, positions and orders ---------------------------------------

type randomGame struct {
	board, setup []byte
	position     Position
	orders       []Order
	places       []string
	steps        map[string][]string // place -> places the unit there can enter
}

func newRandomGame(chance *rand.Rand) randomGame {
	size := 6 + chance.Intn(9)
	terrains := []string{"land", "coast", "coast", "coast", "sea", "sea"}
	board := MapDefinition{SchemaVersion: 1, ID: "random-map", Version: 1}
	terrain, coasts := map[string]string{}, map[string][]string{}
	for index := 0; index < size; index++ {
		region := Region{ID: fmt.Sprintf("p%02d", index), Terrain: terrains[chance.Intn(len(terrains))]}
		if index < 3 { // the home of a country
			region.Terrain, region.SupplyCenter = terrains[chance.Intn(4)], true
		}
		if region.Terrain == "coast" && chance.Intn(6) == 0 {
			region.Coasts = []string{"nc", "sc"}
		}
		terrain[region.ID], coasts[region.ID] = region.Terrain, region.Coasts
		board.Regions = append(board.Regions, region)
	}
	links := map[string]map[string][]string{"Army": {}, "Fleet": {}}
	connect := func(kind, mode, from, to string) {
		board.Connections = append(board.Connections, Connection{From: from, To: to, Modes: []string{mode}})
		links[kind][from] = append(links[kind][from], to)
		links[kind][to] = append(links[kind][to], from)
	}
	waters := func(place string) string {
		if names := coasts[place]; len(names) > 0 {
			return place + "/" + names[chance.Intn(len(names))]
		}
		return place
	}
	for one := 0; one < size; one++ {
		for two := one + 1; two < size; two++ {
			if two != one+1 && chance.Intn(100) >= 28 {
				continue
			}
			from, to := board.Regions[one].ID, board.Regions[two].ID
			if terrain[from] != "sea" && terrain[to] != "sea" {
				connect("Army", "army", from, to)
			}
			if terrain[from] != "land" && terrain[to] != "land" && (terrain[from] == "sea" || terrain[to] == "sea" || chance.Intn(2) == 0) {
				connect("Fleet", "fleet", waters(from), waters(to))
			}
		}
	}
	nations := []string{"Red", "Blue", "Gold"}
	setup := SetupDefinition{ID: "random-setup", MapID: board.ID, MapVersion: 1, Nations: nations, Homes: map[string][]string{"Red": {"p00"}, "Blue": {"p01"}, "Gold": {"p02"}}}
	game := randomGame{steps: map[string][]string{}, position: Position{Phase: Phase{Year: 1901, Season: "Fall", Type: "Movement"}, Units: map[string]Unit{}, SupplyCenters: map[string]string{}}}
	for _, region := range board.Regions {
		if chance.Intn(100) >= 78 {
			continue
		}
		kind, place := "Army", region.ID
		if region.Terrain == "sea" || region.Terrain == "coast" && chance.Intn(3) == 0 {
			kind, place = "Fleet", waters(region.ID)
		}
		game.position.Units[place] = Unit{Nation: nations[chance.Intn(len(nations))], Type: kind}
		game.steps[place] = links[kind][place]
		game.places = append(game.places, place)
	}
	game.board, _ = json.Marshal(board)
	game.setup, _ = json.Marshal(setup)
	game.giveOrders(chance, terrain, links["Fleet"])
	return game
}

func province(place string) string {
	name, _, _ := strings.Cut(place, "/")
	return name
}

// giveOrders makes units attack, help and convoy each other. GoDip turns the
// illegal ones into holds, in both ways of deciding the phase.
func (game *randomGame) giveOrders(chance *rand.Rand, terrain map[string]string, waters map[string][]string) {
	orders := map[string]Order{}
	for _, place := range chance.Perm(len(game.places)) {
		from := game.places[place]
		if _, busy := orders[from]; busy || game.position.Units[from].Type != "Army" || terrain[from] != "coast" || chance.Intn(100) >= 45 {
			continue
		}
		// A chain of free fleets from this coast to another one.
		fleets, here := []string{}, from
		for len(fleets) < 4 {
			var next []string
			for _, water := range waters[here] {
				_, busy := orders[water]
				used := strings.Contains(strings.Join(fleets, ","), water)
				if terrain[province(water)] == "sea" && game.position.Units[water].Type == "Fleet" && !busy && !used {
					next = append(next, water)
				}
			}
			if len(next) == 0 {
				break
			}
			here = next[chance.Intn(len(next))]
			fleets = append(fleets, here)
			var shores []string
			for _, shore := range waters[here] {
				if terrain[province(shore)] == "coast" && province(shore) != from {
					shores = append(shores, province(shore))
				}
			}
			if len(shores) > 0 && (chance.Intn(2) == 0 || len(fleets) == 4) {
				to := shores[chance.Intn(len(shores))]
				kind := "move_via_convoy"
				if chance.Intn(3) == 0 {
					kind = "move"
				}
				orders[from] = Order{Kind: kind, From: from, To: to}
				for _, fleet := range fleets {
					orders[fleet] = Order{Kind: "convoy", From: fleet, SupportedFrom: from, To: to}
				}
				break
			}
		}
	}
	for _, from := range game.places {
		if _, busy := orders[from]; !busy && len(game.steps[from]) > 0 && chance.Intn(100) < 58 {
			orders[from] = Order{Kind: "move", From: from, To: game.steps[from][chance.Intn(len(game.steps[from]))]}
		}
	}
	for _, from := range game.places {
		if _, busy := orders[from]; busy || chance.Intn(100) >= 80 {
			continue
		}
		var choices []Order
		for _, near := range game.steps[from] {
			for _, other := range game.places {
				if other == from {
					continue
				}
				order, moves := orders[other]
				moves = moves && strings.HasPrefix(order.Kind, "move")
				if moves && province(order.To) == province(near) {
					choices = append(choices, Order{Kind: "support_move", From: from, SupportedFrom: other, To: order.To})
				}
				if !moves && province(other) == province(near) {
					choices = append(choices, Order{Kind: "support_hold", From: from, Target: other})
				}
			}
		}
		if len(choices) > 0 {
			orders[from] = choices[chance.Intn(len(choices))]
		}
	}
	for _, from := range game.places {
		if order, found := orders[from]; found {
			game.orders = append(game.orders, order)
		}
	}
}

// retreats lists every legal retreat after the phase.
func (game *randomGame) retreats(t *testing.T, position Position) []string {
	t.Helper()
	var result []string
	for from, unit := range position.Dislodged {
		var orders []Order
		for _, to := range game.steps[from] {
			orders = append(orders, Order{Kind: "retreat", From: from, To: to})
		}
		checked, err := Validate(game.board, game.setup, Request{Position: &position, Orders: orders})
		if err != nil {
			t.Fatal(err)
		}
		for index, answer := range checked.OrderValidations {
			if answer == "OK" {
				result = append(result, unit.Nation+" "+from+" "+orders[index].To)
			}
		}
	}
	sort.Strings(result)
	return result
}

func (game *randomGame) describe() string {
	text, _ := json.MarshalIndent(map[string]any{"board": json.RawMessage(game.board), "units": game.position.Units, "orders": game.orders}, "", " ")
	return string(text)
}

// The most important test: when every battle follows the ordinary rules, the
// phase must end exactly as GoDip ends it on its own.
func TestTheOrdinaryRulesGiveGoDipsOwnResult(t *testing.T) {
	chance := rand.New(rand.NewSource(20261227))
	kinds, dislodged, landings := map[string]int{}, 0, 0
	for attempt := 0; attempt < 6000; attempt++ {
		game := newRandomGame(chance)
		request := Request{Position: &game.position, Orders: game.orders}
		want, err := Resolve(game.board, game.setup, request)
		if err != nil {
			t.Fatal(err)
		}
		got, err := DecideBattles(game.board, game.setup, request, BattleAnswers{Rest: true})
		if err != nil {
			t.Fatalf("attempt %d: %v\n%s", attempt, err, game.describe())
		}
		if got.Waiting || got.Phase != want.Phase || !reflect.DeepEqual(got.Units, want.Units) || !reflect.DeepEqual(got.Dislodged, want.Dislodged) ||
			!reflect.DeepEqual(game.retreats(t, got.Position), game.retreats(t, want.Position)) {
			t.Fatalf("attempt %d: got %+v\nwant %+v\nbattles %+v\n%s", attempt, got.Position, want.Position, got.Battles, game.describe())
		}
		for _, battle := range got.Battles {
			kinds[battle.Kind]++
			if battle.Winner == nil || *battle.Winner != battle.Usual || !battle.ByRules {
				t.Fatalf("attempt %d: not decided by the rules: %+v", attempt, battle)
			}
			for _, side := range battle.Sides {
				if side.Convoyed {
					landings++
				}
			}
		}
		dislodged += len(got.Dislodged)
	}
	t.Logf("battles %v, dislodged units with a retreat %d, landings %d", kinds, dislodged, landings)
	if kinds[inProvince] < 1000 || kinds[onBorder] < 300 || kinds[onApproach] < 30 || dislodged < 300 || landings < 300 {
		t.Fatalf("the random games are too quiet to prove anything: %v %d %d", kinds, dislodged, landings)
	}
}

// Any answers must lead to a possible position, and it cannot matter in which
// order the battles are answered.
func TestAnyAnswersGiveAPossiblePositionInAnyOrder(t *testing.T) {
	chance := rand.New(rand.NewSource(27122026))
	most := 0
	for attempt := 0; attempt < 2500; attempt++ {
		game := newRandomGame(chance)
		request := Request{Position: &game.position, Orders: game.orders}
		known := map[string]string{}
		// Choose the answer the first time a battle turns up, and remember it.
		choose := func(battle Battle) string {
			if answer, found := known[battle.ID]; found {
				return answer
			}
			pick := chance.Intn(len(battle.Sides) + 1)
			if pick == len(battle.Sides) && !battle.Draw {
				pick = 0
			}
			known[battle.ID] = ""
			if pick < len(battle.Sides) {
				known[battle.ID] = battle.Sides[pick].From
			}
			return known[battle.ID]
		}
		var results []BattleResult
		for _, oneAtATime := range []bool{false, true} {
			answers := map[string]string{}
			for rounds := 1; ; rounds++ {
				result, err := DecideBattles(game.board, game.setup, request, BattleAnswers{Winners: answers})
				if err != nil {
					t.Fatalf("attempt %d: %v\n%s", attempt, err, game.describe())
				}
				if !result.Waiting {
					results = append(results, result)
					if !oneAtATime {
						most = max(most, rounds-1)
					}
					break
				}
				var open []Battle
				for _, battle := range result.Battles {
					if battle.Winner == nil {
						open = append(open, battle)
					}
				}
				if oneAtATime {
					open = open[len(open)-1:]
				}
				for _, battle := range open {
					if _, again := answers[battle.ID]; again {
						t.Fatalf("attempt %d: asked twice about %s", attempt, battle.ID)
					}
					answers[battle.ID] = choose(battle)
				}
			}
		}
		if !reflect.DeepEqual(results[0].Position, results[1].Position) || len(results[0].Battles) != len(results[1].Battles) {
			t.Fatalf("attempt %d: the order of the answers mattered\n%+v\n%+v\n%s", attempt, results[0], results[1], game.describe())
		}
		after := results[0]
		for _, battle := range after.Battles {
			if battle.Kind != inProvince || *battle.Winner == "" {
				continue
			}
			for _, side := range battle.Sides {
				place := side.To
				if place == "" {
					place = side.From
				}
				if side.From == *battle.Winner && after.Units[place] != side.Unit {
					t.Fatalf("attempt %d: the winner of %s is not there\n%s", attempt, battle.ID, game.describe())
				}
			}
		}
	}
	t.Logf("most rounds of answers in one phase: %d", most)
}
