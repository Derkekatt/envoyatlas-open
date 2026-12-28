package bridge

import (
	"encoding/json"
	"math/rand"
	"reflect"
	"sort"
	"testing"

	"github.com/zond/godip"
)

// Two units move against each other, and one of them gets help from the other
// one's own country. That help cannot drive the other one away, but it still
// counts in the defence. GoDip v0.6.5 forgets the last part; see faceToFace.
func faceToFaceCase(t *testing.T) *battleCase {
	// Red a attacks b with help from Red d. Blue b attacks a with help from Red c.
	return newBattleCase(t, "Red a", "Blue b", "Red c", "Red d").move("a", "b").move("b", "a").
		order(Order{Kind: "support_move", From: "d", SupportedFrom: "a", To: "b"}).
		order(Order{Kind: "support_move", From: "c", SupportedFrom: "b", To: "a"})
}

func (test *battleCase) judged() Result {
	test.t.Helper()
	board, setup := battleBoard(test.t)
	result, err := Resolve(board, setup, Request{Position: &test.position, Orders: test.orders})
	if err != nil {
		test.t.Fatal(err)
	}
	return result
}

func TestHelpFromTheOtherCountryCountsInTheDefence(t *testing.T) {
	equal := faceToFaceCase(t)
	result := equal.judged()
	if !reflect.DeepEqual(result.Units, equal.position.Units) || len(result.Dislodged) != 0 {
		t.Fatalf("two against two: nobody moves, got %+v", result.Position)
	}
	if result.Resolutions["a"] != "ErrBounce:b" || result.Resolutions["b"] != "ErrBounce:a" {
		t.Fatalf("both must be told who stopped them: %v", result.Resolutions)
	}

	// Without the help from c it is two against one.
	alone := faceToFaceCase(t)
	alone.orders = alone.orders[:3]
	result = alone.judged()
	if result.Units["b"].Nation != "Red" || result.Dislodgers["a"] != "b" {
		t.Fatalf("two against one: Red drives Blue away, got %+v", result.Position)
	}
}

// The game master sees the same battle: nobody wins it by the ordinary rules,
// also when an earlier answer has made it a new situation.
func TestTheGameMasterSeesTheSameDefence(t *testing.T) {
	test := faceToFaceCase(t)
	battle := test.waits("border:a:b").Battles[0]
	if battle.Usual != "" || !battle.Draw {
		t.Fatalf("two against two is a draw: %+v", battle)
	}
	test.position.Units["east"], test.position.Units["e"] = Unit{Nation: "Blue", Type: "Army"}, Unit{Nation: "Gold", Type: "Army"}
	test.move("east", "e")
	test.winners["province:e"] = "east" // one against one, so this is unusual
	for _, battle := range test.waits("border:a:b").Battles {
		if battle.Kind == onBorder && battle.Usual != "" {
			t.Fatalf("still two against two: %+v", battle)
		}
	}
}

// The official rules, worked out in a different way ---------------------------
//
// Chapter 5 of the DATC (Diplomacy Adjudicator Test Cases 3.0) says the rules
// as equations: if you know which moves succeed, you can work out how strong
// every attack and defence is, and then which moves succeed. Here every
// combination of results is tried. When one of them fits the equations, it is
// the right one, and the judge must have found it.

type officialRules struct {
	*battlefield
	moved map[*fighter]bool
}

func (rules officialRules) driven(one *fighter) bool {
	if rules.moved[one] {
		return false
	}
	for _, other := range rules.fighters {
		if rules.moved[other] && other.to.Super() == one.at.Super() {
			return true
		}
	}
	return false
}

// meets says whether the two move against each other, both by land or both as fleets.
func (rules officialRules) meets(one, other *fighter) bool {
	return other != nil && other.to != "" && one.to.Super() == other.at.Super() && other.to.Super() == one.at.Super() && !one.convoyed && !other.convoyed
}

// stops says whether a move can stop others that want to enter the same place.
// It cannot when it never got across, or lost against the unit it met.
func (rules officialRules) stops(one *fighter) bool {
	there := rules.home[one.to.Super()]
	return rules.path(one) && !(rules.meets(one, there) && rules.moved[there])
}

func (rules officialRules) path(one *fighter) bool {
	return !one.convoyed || rules.canCross(one, nil, func(fleet *fighter) bool { return !rules.driven(fleet) })
}

// help counts the supports for a move, or for a unit that stays when to is "".
func (rules officialRules) help(one *fighter, without godip.Nation) int {
	count := 0
	for _, helper := range rules.fighters {
		order, _, found := rules.judge.Order(helper.at)
		if !found || order.Type() != godip.Support || helper.unit.Nation == without {
			continue
		}
		targets, aim := order.Targets(), godip.Province("")
		if one.to == "" {
			if len(targets) != 2 || targets[1].Super() != one.at.Super() {
				continue
			}
		} else if aim = one.to.Super(); len(targets) != 3 || !targets[1].Contains(one.at) || !targets[2].Contains(one.to) {
			continue
		}
		cut := rules.driven(helper)
		for _, other := range rules.fighters {
			cut = cut || other.to != "" && other.to.Super() == helper.at.Super() && other.unit.Nation != helper.unit.Nation &&
				other.at.Super() != aim && rules.path(other)
		}
		if !cut {
			count++
		}
	}
	return count
}

func (rules officialRules) fits() bool {
	for _, one := range rules.fighters {
		if one.to == "" {
			continue
		}
		there := rules.home[one.to.Super()]
		facing := rules.meets(one, there)
		attack, against := 0, 0
		if there == nil || !facing && rules.moved[there] {
			attack = 1 + rules.help(one, "")
		} else {
			if there.unit.Nation != one.unit.Nation {
				attack = 1 + rules.help(one, there.unit.Nation)
			}
			against = 1
			if facing || there.to == "" {
				against += rules.help(there, "")
			}
		}
		if !rules.path(one) {
			attack = 0
		}
		for _, other := range rules.fighters {
			if other != one && other.to != "" && other.to.Super() == one.to.Super() && rules.stops(other) {
				against = max(against, 1+rules.help(other, ""))
			}
		}
		if rules.moved[one] != (attack > against) {
			return false
		}
	}
	return true
}

// retreats lists where the beaten units may go: not where a unit stands now,
// not to where the winner came from by land, and not to an empty province that
// several units fought for.
func (rules officialRules) retreats(game randomGame) []string {
	var result []string
	for _, beaten := range rules.fighters {
		if !rules.driven(beaten) {
			continue
		}
		for _, to := range game.steps[string(beaten.at)] {
			place, open := godip.Province(to).Super(), true
			for _, other := range rules.fighters {
				if rules.moved[other] {
					open = open && other.to.Super() != place && (other.to.Super() != beaten.at.Super() || other.convoyed || other.at.Super() != place)
				} else {
					stays := other.at.Super() == place && !rules.driven(other)
					fought := other.to != "" && other.to.Super() == place && rules.stops(other)
					open = open && !stays && !fought
				}
			}
			if open {
				result = append(result, string(beaten.unit.Nation)+" "+string(beaten.at)+" "+to)
			}
		}
	}
	sort.Strings(result)
	return result
}

func TestTheJudgeFollowsTheOfficialRules(t *testing.T) {
	compareWithTheOfficialRules(t, 20261228, 6000)
}

func compareWithTheOfficialRules(t *testing.T, seed int64, attempts int) {
	chance := rand.New(rand.NewSource(seed))
	checked, several, rare, retreats, wrong := 0, 0, 0, 0, 0
	for attempt := 0; attempt < attempts; attempt++ {
		game := newRandomGame(chance)
		start, err := LoadMap(game.board, game.setup, &game.position)
		if err != nil {
			t.Fatal(err)
		}
		given := make(map[godip.Province]godip.Adjudicator)
		for _, input := range game.orders {
			if given[godip.Province(input.From)], err = makeOrder(input); err != nil {
				t.Fatal(err)
			}
		}
		field, err := newBattlefield(start, given, BattleAnswers{})
		if err != nil {
			t.Fatal(err)
		}
		var movers []*fighter
		voyages := false
		for _, one := range field.fighters {
			if one.to != "" {
				movers, voyages = append(movers, one), voyages || one.convoyed
			}
		}
		// Every combination, the ones with the most moves first: units that
		// follow each other in a circle all move, although "nobody" fits too.
		var found map[*fighter]bool
		answers := 0
		for number := 1<<len(movers) - 1; number >= 0 && len(movers) <= 11; number-- {
			moved := make(map[*fighter]bool, len(movers))
			for index, one := range movers {
				moved[one] = number>>index&1 == 1
			}
			if (officialRules{field, moved}).fits() {
				answers++
				if found == nil || count(moved) > count(found) {
					found = moved
				}
			}
		}
		if answers == 0 || answers > 1 && voyages {
			several++ // a paradox with a convoy, where the rules need a rule of their own
			continue
		}
		checked++
		for _, one := range movers {
			if other := field.home[one.to.Super()]; other != nil && other.to.Super() == one.at.Super() {
				for _, support := range field.supports(one, one.to) {
					if support.Nation == string(other.unit.Nation) {
						rare++
					}
				}
			}
			if found[one] != field.usual[one] {
				wrong++
				if wrong <= 3 {
					t.Errorf("attempt %d: %s to %s succeeds in the official rules: %v, here: %v\n%s", attempt, one.at, one.to, found[one], field.usual[one], game.describe())
				}
			}
		}
		after, err := Resolve(game.board, game.setup, Request{Position: &game.position, Orders: game.orders})
		if err != nil {
			t.Fatal(err)
		}
		want, got := (officialRules{field, found}).retreats(game), game.retreats(t, after.Position)
		retreats += len(want)
		if !reflect.DeepEqual(got, want) {
			wrong++
			if wrong <= 3 {
				t.Errorf("attempt %d: retreats in the official rules: %v, here: %v\n%s", attempt, want, got, game.describe())
			}
		}
	}
	t.Logf("%d phases, %d times help from the other country, %d retreats, %d with a paradox, %d judged in another way", checked, rare, retreats, several, wrong)
	if checked < attempts*9/10 || rare < attempts/60 || retreats < attempts/20 {
		t.Fatalf("the random games are too quiet to prove anything: %d %d %d", checked, rare, retreats)
	}
}

func count(moved map[*fighter]bool) int {
	total := 0
	for _, yes := range moved {
		if yes {
			total++
		}
	}
	return total
}

// Two other things that GoDip does in its own way ----------------------------

// with adds connections to the board of the battles.
func (test *battleCase) with(more ...Connection) Result {
	test.t.Helper()
	board, setup := battleBoard(test.t)
	var data MapDefinition
	if err := json.Unmarshal(board, &data); err != nil {
		test.t.Fatal(err)
	}
	data.Connections = append(data.Connections, more...)
	board, _ = json.Marshal(data)
	result, err := Resolve(board, setup, Request{Position: &test.position, Orders: test.orders})
	if err != nil {
		test.t.Fatal(err)
	}
	return result
}

func TestAnArmyBreaksSupportAlsoWhenItComesBySeaToANeighbour(t *testing.T) {
	shore := Connection{From: "west", To: "east", Modes: []string{"army"}}
	for _, kind := range []string{"move", "move_via_convoy"} {
		result := newBattleCase(t, "Blue d", "Blue east", "Gold e", "Red west", "Red *strait").move("d", "e").
			order(Order{Kind: "support_move", From: "east", SupportedFrom: "d", To: "e"}).
			order(Order{Kind: kind, From: "west", To: "east"}).
			order(Order{Kind: "convoy", From: "strait", SupportedFrom: "west", To: "east"}).with(shore)
		if result.Units["e"].Nation != "Gold" || result.Resolutions["east"] != "ErrSupportBroken:west" || result.Resolutions["d"] != "ErrBounce:e" {
			t.Fatalf("%s: the attack on east must break the support: %+v", kind, result)
		}
	}
	// The exception: it cannot save its own fleet by attacking the unit that helps to sink it.
	result := newBattleCase(t, "Blue *north", "Blue *east", "Red west", "Red *strait").move("north", "strait").
		order(Order{Kind: "support_move", From: "east", SupportedFrom: "north", To: "strait"}).
		order(Order{Kind: "move_via_convoy", From: "west", To: "east"}).
		order(Order{Kind: "convoy", From: "strait", SupportedFrom: "west", To: "east"}).with(shore)
	if result.Units["strait"].Nation != "Blue" || result.Units["west"].Nation != "Red" {
		t.Fatalf("the fleet is sunk, so the army stays at home: %+v", result)
	}
}

// The map maker added the second connection by hand, so it is a line of its own.
func TestAWayForArmiesAndAWayForFleetsCanBeOnALineEach(t *testing.T) {
	land, sea := Connection{From: "west", To: "east", Modes: []string{"army"}}, Connection{From: "east", To: "west", Modes: []string{"fleet"}}
	for _, lines := range [][]Connection{{land, sea}, {sea, land}} {
		for _, unit := range []string{"Red west", "Red *west"} {
			if result := newBattleCase(t, unit).move("west", "east").with(lines...); result.Units["east"].Nation != "Red" {
				t.Errorf("%s cannot go to east when the lines are %v: %v", unit, lines, result.Resolutions)
			}
		}
	}
}
