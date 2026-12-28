package bridge

import (
	"fmt"
	"maps"
	"sort"
	"strings"

	"github.com/zond/godip"
	"github.com/zond/godip/orders"
	"github.com/zond/godip/state"
	"github.com/zond/godip/variants/classical"
)

// In some games the game master says who wins each battle, for example because
// the players fight it out in another game (home/battles.py). The orders still
// decide where units meet, but the supports are then only information.
//
// DecideBattles takes the locked orders of a movement phase and the answers so
// far. It returns either the battles that can be decided now or the finished
// phase. Battles can depend on each other: an army only has to fight for a
// province if the unit there did not get away. The answers therefore come in
// rounds, and every call starts again from the orders and all the answers.
//
// GoDip still carries out the phase. It moves the units, removes the beaten
// ones and knows who can retreat where. Only the answer to "does this move
// succeed?" comes from this file.

// BattleAnswers is what has been decided so far.
type BattleAnswers struct {
	// Winners maps the ID of a battle to the place the winner came from, which
	// is its own place for a defender. "" means that nobody won.
	Winners map[string]string `json:"winners"`
	// Rest lets the ordinary rules decide every battle without an answer.
	Rest bool `json:"rest,omitempty"`
}

// The kinds of battle.
const (
	// inProvince: who has the province after the phase.
	inProvince = "province"
	// onBorder: two units move against each other. The loser stays at home.
	onBorder = "border"
	// onApproach: several units want a province whose own unit moves on in a
	// circle. The winner is the only one that still tries to enter.
	onApproach = "approach"
)

// Battle is one meeting between units of different countries.
type Battle struct {
	ID     string   `json:"id"`
	Kind   string   `json:"kind"`
	Places []string `json:"places"`
	Sides  []Side   `json:"sides"`
	// Draw is true when the battle may end without a winner.
	Draw bool `json:"draw,omitempty"`
	// Usual is the winner by the ordinary rules, "" for nobody.
	Usual string `json:"usual"`
	// Winner is null while the battle waits for an answer.
	Winner *string `json:"winner"`
	// ByRules is true when nobody answered and the ordinary rules decided.
	ByRules bool `json:"by_rules,omitempty"`
}

// Side is one unit in a battle. To is empty for the one that defends its place.
type Side struct {
	From string `json:"from"`
	To   string `json:"to,omitempty"`
	Unit
	Convoyed bool      `json:"convoyed,omitempty"`
	Supports []Support `json:"supports,omitempty"`
}

// Support is a unit that was ordered to help one side. Cut means that it does
// not count by the ordinary rules, because it was attacked or dislodged itself.
type Support struct {
	From string `json:"from"`
	Unit
	Cut bool `json:"cut,omitempty"`
}

// BattleResult holds the unchanged position while battles are waiting.
type BattleResult struct {
	Result
	Waiting bool     `json:"waiting"`
	Battles []Battle `json:"battles"`
}

// fighter is one unit on the map during the phase.
type fighter struct {
	at, to   godip.Province // exact places; to is "" for a unit that stays
	unit     godip.Unit
	convoyed bool
	landed   bool     // convoyed, and the way across is safe
	waiting  bool     // nobody knows yet whether the move succeeds
	moved    bool     // it succeeded
	reason   error    // why it failed
	standoff bool     // nobody got in, so the province is closed for retreats
	beatenBy *fighter // the winner on the border
	lostTo   *fighter // the one that took its place
}

// battlefield works out one phase from the beginning.
type battlefield struct {
	judge    *state.State // the position with the legal orders
	fighters []*fighter   // sorted by place, so that every call does the same
	home     map[godip.Province]*fighter
	usual    map[*fighter]bool // the moves that succeed by the ordinary rules
	answers  BattleAnswers
	used     map[string]bool
	unusual  bool // an answer was different from the ordinary rules
	decided  []Battle
	open     []Battle
	err      error
}

// battleOutcome is the resolution of a move that lost or drew its battle.
type battleOutcome struct {
	result string
	place  godip.Province
}

func (outcome battleOutcome) Error() string {
	return outcome.result + ":" + string(outcome.place)
}

// decidedMove is a move whose result is known before GoDip carries out the phase.
type decidedMove struct {
	godip.Adjudicator
	reason   error
	standoff bool
}

func (order decidedMove) Adjudicate(r godip.Resolver) error {
	if order.standoff {
		r.AddBounce(order.Targets()[0], order.Targets()[1])
	}
	return order.reason
}

// fleetView lets GoDip's convoy search ask which fleets can be counted on.
type fleetView struct {
	*state.State
	counts func(godip.Province) bool
}

func (view fleetView) Resolve(place godip.Province) error {
	if view.counts != nil && view.counts(place) {
		return nil
	}
	return godip.ErrConvoyDislodged{Province: place}
}

// DecideBattles returns the battles that wait for an answer, or the position
// after the phase when nothing waits. The decided battles are always included.
func DecideBattles(mapJSON, setupJSON []byte, request Request, answers BattleAnswers) (BattleResult, error) {
	if request.Position == nil || request.Position.Phase.Type != string(godip.Movement) {
		return BattleResult{}, fmt.Errorf("battles krever en bevegelsesfase")
	}
	start, err := LoadMap(mapJSON, setupJSON, request.Position)
	if err != nil {
		return BattleResult{}, err
	}
	given := make(map[godip.Province]godip.Adjudicator, len(request.Orders))
	for _, input := range request.Orders {
		order, err := makeOrder(input)
		if err != nil {
			return BattleResult{}, err
		}
		given[godip.Province(input.From)] = protectBlockedOrder(order, start.Graph())
	}
	if len(given) != len(request.Orders) {
		return BattleResult{}, fmt.Errorf("en enhet kan bare ha én ordre")
	}
	field, err := newBattlefield(start, given, answers)
	if err != nil {
		return BattleResult{}, err
	}
	if err := field.fight(); err != nil {
		return BattleResult{}, err
	}
	if len(field.used) != len(answers.Winners) {
		return BattleResult{}, fmt.Errorf("et svar gjelder et slag som ikke finnes")
	}
	if len(field.open) > 0 {
		return BattleResult{Result: resultFromState(start), Waiting: true, Battles: append(field.decided, field.open...)}, nil
	}
	after, err := field.carryOut(start, given)
	if err != nil {
		return BattleResult{}, err
	}
	return BattleResult{Result: resultFromState(after), Battles: append([]Battle{}, field.decided...)}, nil
}

// withOrders gives the same position its own copy of everything that changes.
func withOrders(start *state.State, given map[godip.Province]godip.Adjudicator) (*state.State, error) {
	judge := state.New(start.Graph(), start.Phase(), classical.BackupRule, nil, nil)
	units, centers, dislodged, dislodgers, bounces, _ := start.Dump()
	judge.Load(maps.Clone(units), maps.Clone(centers), maps.Clone(dislodged), maps.Clone(dislodgers),
		maps.Clone(bounces), make(map[godip.Province]godip.Adjudicator, len(given)))
	for from, order := range given {
		if err := judge.SetOrder(from, order); err != nil {
			return nil, err
		}
	}
	return judge, nil
}

func newBattlefield(start *state.State, given map[godip.Province]godip.Adjudicator, answers BattleAnswers) (*battlefield, error) {
	ordinary, err := withOrders(start, given)
	if err != nil {
		return nil, err
	}
	if err := ordinary.Next(); err != nil {
		return nil, err
	}
	judge, err := withOrders(start, given)
	if err != nil {
		return nil, err
	}
	// GoDip does the same first: an illegal order becomes a hold.
	for from, order := range given {
		if _, err := order.Validate(judge); err != nil {
			delete(judge.Orders(), from)
		}
	}
	field := &battlefield{judge: judge, answers: answers, home: make(map[godip.Province]*fighter),
		usual: make(map[*fighter]bool), used: make(map[string]bool)}
	for place, unit := range judge.Units() {
		one := &fighter{at: place, unit: unit}
		if order, key, found := judge.Order(place); found && order.Type() == godip.Move {
			one.to, one.waiting = order.Targets()[1], true
			one.convoyed = orders.MustConvoy(fleetView{State: judge}, place)
			field.usual[one] = ordinary.Resolutions()[key] == nil
		}
		field.fighters = append(field.fighters, one)
		field.home[place.Super()] = one
	}
	sort.Slice(field.fighters, func(i, j int) bool { return field.fighters[i].at < field.fighters[j].at })
	return field, nil
}

// fight goes on until everything is decided or somebody has to answer.
func (field *battlefield) fight() error {
	for {
		field.open = nil
		progress := field.cross()
		progress = field.meet() || progress
		progress = field.arrive() || progress
		if !progress && len(field.open) == 0 {
			// Whoever still waits is waiting for the next one in a circle.
			progress = field.turnCircles()
		}
		if field.err != nil {
			return field.err
		}
		if progress {
			continue
		}
		if len(field.open) == 0 {
			for _, one := range field.fighters {
				if one.waiting {
					return fmt.Errorf("slagene kan ikke avgjøres: %v venter fortsatt", one.at)
				}
			}
		}
		return nil
	}
}

// cross finds out which convoyed armies get across. The battles at sea come first.
func (field *battlefield) cross() bool {
	progress := false
	for _, army := range field.fighters {
		if !army.waiting || !army.convoyed || army.landed {
			continue
		}
		if field.canCross(army, nil, func(fleet *fighter) bool { return fleet.lostTo == nil && len(field.attackers(fleet.at)) == 0 }) {
			army.landed, progress = true, true
		} else if !field.canCross(army, nil, func(fleet *fighter) bool { return fleet.lostTo == nil }) {
			field.fail(army, godip.ErrMissingConvoyPath)
			progress = true
		}
	}
	return progress
}

// canCross uses GoDip's own search, with the fleets that count and were
// ordered to convoy this army. avoid may close one province.
func (field *battlefield) canCross(army *fighter, avoid *godip.Province, counts func(*fighter) bool) bool {
	view := fleetView{field.judge, func(place godip.Province) bool { return counts(field.home[place.Super()]) }}
	return len(orders.ConvoyPathFinder{ConvoyPathFilter: orders.ConvoyPathFilter{Validator: view, Source: army.at,
		Destination: army.to, ResolveConvoys: true, MinLengthAtDestination: 1, AvoidProvince: avoid}}.Any()) > 1
}

// opponent is the unit that moves the opposite way across the same border.
func (field *battlefield) opponent(one *fighter) *fighter {
	other := field.home[one.to.Super()]
	if other == nil || !one.waiting || !other.waiting || one.convoyed || other.convoyed || other.to.Super() != one.at.Super() {
		return nil
	}
	return other
}

// meet decides the fights between units that move against each other.
func (field *battlefield) meet() bool {
	progress := false
	for _, one := range field.fighters {
		other := field.opponent(one)
		if other == nil || other.at < one.at {
			continue
		}
		if one.unit.Nation == other.unit.Nation {
			field.fail(one, godip.ErrBounce{Province: other.at})
			field.fail(other, godip.ErrBounce{Province: one.at})
			progress = true
			continue
		}
		winner, decided := field.battle(onBorder, []*fighter{one, other}, nil)
		if !decided {
			continue
		}
		for _, side := range []*fighter{one, other} {
			if side != winner {
				field.fail(side, lost(winner, side.to))
				side.beatenBy = winner
			}
		}
		progress = true
	}
	return progress
}

// arrive decides every province where all the attackers are known and the unit
// that stood there has either left or stayed.
func (field *battlefield) arrive() bool {
	progress := false
	for _, place := range field.targets() {
		attackers := field.attackers(place)
		if !field.arrived(attackers) {
			continue
		}
		defender := field.home[place]
		if defender != nil && defender.waiting {
			continue
		}
		if defender != nil && defender.moved {
			defender = nil
		}
		if defender != nil {
			// Nobody can drive out a unit of its own country.
			foreign := attackers[:0:0]
			for _, attacker := range attackers {
				if attacker.unit.Nation == defender.unit.Nation {
					field.fail(attacker, godip.ErrBounce{Province: defender.at})
					progress = true
				} else {
					foreign = append(foreign, attacker)
				}
			}
			attackers = foreign
			if len(attackers) == 0 {
				continue
			}
			if len(attackers) == 1 && defender.beatenBy == attackers[0] {
				field.succeed(attackers[0], defender)
				progress = true
				continue
			}
		} else if len(attackers) == 1 {
			field.succeed(attackers[0], nil)
			progress = true
			continue
		}
		winner, decided := field.contest(inProvince, attackers, defender)
		if !decided {
			continue
		}
		if winner != nil && winner != defender {
			field.succeed(winner, defender)
		}
		progress = true
	}
	return progress
}

// contest finds the winner and turns back the others. Units of one country do
// not fight each other: then the ordinary rules say which of them gets in.
func (field *battlefield) contest(kind string, attackers []*fighter, defender *fighter) (*fighter, bool) {
	same := defender == nil
	for _, attacker := range attackers {
		same = same && attacker.unit.Nation == attackers[0].unit.Nation
	}
	winner, decided := field.usualWinner(attackers, defender), true
	if !same {
		winner, decided = field.battle(kind, attackers, defender)
	}
	if !decided {
		return nil, false
	}
	for _, attacker := range attackers {
		if attacker == winner {
			continue
		}
		reason := lost(winner, attacker.to)
		if same {
			other := attackers[0]
			if other == attacker {
				other = attackers[1]
			}
			reason = godip.ErrBounce{Province: other.at}
		}
		field.fail(attacker, reason)
		attacker.standoff = winner == nil
	}
	return winner, true
}

// turnCircles handles units that all wait for the next one to leave. Without
// anybody else in the way the whole circle moves.
func (field *battlefield) turnCircles() bool {
	progress := false
	seen := make(map[*fighter]bool)
	for _, first := range field.fighters {
		var path []*fighter
		one := first
		for one != nil && one.waiting && !seen[one] {
			seen[one] = true
			path = append(path, one)
			one = field.home[one.to.Super()]
		}
		start := -1
		for index, member := range path {
			if member == one {
				start = index
			}
		}
		if start < 0 {
			continue
		}
		// One province at a time: the next one may no longer be part of a circle.
		circle, contested := path[start:], godip.Province("")
		for _, member := range circle {
			if place := member.to.Super(); len(field.attackers(place)) > 1 && (contested == "" || place < contested) {
				contested = place
			}
		}
		if contested != "" {
			_, decided := field.contest(onApproach, field.attackers(contested), nil)
			progress = progress || decided
			continue
		}
		for _, member := range circle {
			field.succeed(member, nil)
		}
		progress = true
	}
	return progress
}

// battle asks for the answer. The second value is false while nobody has given it.
func (field *battlefield) battle(kind string, attackers []*fighter, defender *fighter) (*fighter, bool) {
	sides := append([]*fighter{}, attackers...)
	if defender != nil {
		sides = append(sides, defender)
	}
	usual := field.usualWinner(attackers, defender)
	battle := field.describe(kind, attackers, defender, usual)
	answer, answered := field.answers.Winners[battle.ID]
	if !answered && !field.answers.Rest {
		field.open = append(field.open, battle)
		return nil, false
	}
	winner := usual
	if answered {
		field.used[battle.ID] = true
		winner = nil
		for _, side := range sides {
			if string(side.at) == answer {
				winner = side
			}
		}
		if winner == nil && (answer != "" || !battle.Draw) {
			field.err = fmt.Errorf("ukjent vinner %q i slaget %q", answer, battle.ID)
			return nil, false
		}
	}
	name := ""
	if winner != nil {
		name = string(winner.at)
	}
	battle.Winner, battle.ByRules = &name, !answered
	field.unusual = field.unusual || winner != usual
	field.decided = append(field.decided, battle)
	return winner, true
}

func (field *battlefield) describe(kind string, attackers []*fighter, defender, usual *fighter) Battle {
	battle := Battle{Kind: kind, Places: []string{string(attackers[0].to.Super())}, Draw: defender == nil}
	if kind == onBorder {
		battle.Places = []string{string(attackers[0].at.Super()), string(attackers[1].at.Super())}
	}
	battle.ID = kind + ":" + strings.Join(battle.Places, ":")
	if usual != nil {
		battle.Usual = string(usual.at)
	}
	for _, attacker := range attackers {
		battle.Sides = append(battle.Sides, Side{From: string(attacker.at), To: string(attacker.to), Unit: unitJSON(attacker.unit),
			Convoyed: attacker.convoyed, Supports: field.supports(attacker, attacker.to)})
	}
	if defender != nil {
		battle.Sides = append(battle.Sides, Side{From: string(defender.at), Unit: unitJSON(defender.unit), Supports: field.supports(defender, "")})
	}
	return battle
}

func unitJSON(unit godip.Unit) Unit {
	return Unit{Nation: string(unit.Nation), Type: string(unit.Type)}
}

// supports lists the units that were ordered to help this one, either into a
// province or (to is "") to keep its own. A unit that tried to move gets no
// help at home, just as in the ordinary rules.
func (field *battlefield) supports(side *fighter, to godip.Province) []Support {
	var result []Support
	if to == "" && side.to != "" {
		return result
	}
	for _, helper := range field.fighters {
		order, _, found := field.judge.Order(helper.at)
		if !found || order.Type() != godip.Support {
			continue
		}
		targets := order.Targets()
		if to == "" {
			if len(targets) != 2 || targets[1].Super() != side.at.Super() {
				continue
			}
		} else if len(targets) != 3 || !targets[1].Contains(side.at) || !targets[2].Contains(to) {
			continue
		}
		result = append(result, Support{From: string(helper.at), Unit: unitJSON(helper.unit), Cut: field.cut(helper, to)})
	}
	return result
}

// cut follows the ordinary rule: an attack from anywhere else than the place
// the support is aimed at breaks it, and so does losing one's own place.
func (field *battlefield) cut(helper *fighter, against godip.Province) bool {
	if helper.lostTo != nil {
		return true
	}
	for _, attacker := range field.fighters {
		if attacker.to == "" || attacker.to.Super() != helper.at.Super() || attacker.unit.Nation == helper.unit.Nation ||
			attacker.at.Super() == against.Super() || attacker.reason == godip.ErrMissingConvoyPath {
			continue
		}
		// An army cannot save its own convoy by breaking the support for the
		// attack on the only fleets that carry it.
		if attacker.convoyed && against != "" && !field.canCross(attacker, &against, func(*fighter) bool { return true }) {
			continue
		}
		return true
	}
	return false
}

// usualWinner is the winner by the ordinary rules. As long as every answer has
// followed them, GoDip's own result is exact. After that it is a new situation,
// and the units and supports that are left are counted.
func (field *battlefield) usualWinner(attackers []*fighter, defender *fighter) *fighter {
	if !field.unusual {
		for _, attacker := range attackers {
			if field.usual[attacker] {
				return attacker
			}
		}
		return defender
	}
	border := defender == nil && len(attackers) == 2 && attackers[0].to.Super() == attackers[1].at.Super()
	for _, attacker := range attackers {
		strongest := true
		for _, other := range attackers {
			if other == attacker {
				continue
			}
			mine, theirs := field.strength(attacker, attacker.to, ""), field.strength(other, other.to, "")
			if border {
				mine, theirs = field.strength(attacker, attacker.to, other.unit.Nation), field.strength(other, other.to, attacker.unit.Nation)
			}
			strongest = strongest && mine > theirs
		}
		if defender != nil {
			strongest = strongest && field.strength(attacker, attacker.to, defender.unit.Nation) > field.strength(defender, "", "")
		}
		if strongest {
			return attacker
		}
	}
	return defender
}

// strength counts a unit and its unbroken supports, without help from "without".
func (field *battlefield) strength(side *fighter, to godip.Province, without godip.Nation) int {
	count := 1
	for _, support := range field.supports(side, to) {
		if !support.Cut && (without == "" || support.Nation != string(without)) {
			count++
		}
	}
	return count
}

// targets lists the provinces somebody still tries to enter, in a fixed order.
func (field *battlefield) targets() []godip.Province {
	found := make(map[godip.Province]bool)
	var result []godip.Province
	for _, one := range field.fighters {
		if one.waiting && !found[one.to.Super()] {
			found[one.to.Super()] = true
			result = append(result, one.to.Super())
		}
	}
	sort.Slice(result, func(i, j int) bool { return result[i] < result[j] })
	return result
}

// attackers lists the units that still try to enter a province.
func (field *battlefield) attackers(place godip.Province) []*fighter {
	var result []*fighter
	for _, one := range field.fighters {
		if one.waiting && one.to.Super() == place.Super() {
			result = append(result, one)
		}
	}
	return result
}

// arrived is true when no attacker waits for its convoy or a fight on the border.
func (field *battlefield) arrived(attackers []*fighter) bool {
	for _, attacker := range attackers {
		if attacker.convoyed && !attacker.landed || field.opponent(attacker) != nil {
			return false
		}
	}
	return true
}

func lost(winner *fighter, place godip.Province) error {
	if winner == nil {
		return battleOutcome{"BattleDrawn", place}
	}
	return battleOutcome{"BattleLost", place}
}

func (field *battlefield) fail(one *fighter, reason error) {
	one.waiting, one.reason = false, reason
}

func (field *battlefield) succeed(one, beaten *fighter) {
	one.waiting, one.moved = false, true
	if beaten != nil {
		beaten.lostTo = one
	}
}

// carryOut lets GoDip finish the phase with the results, and checks that every
// unit ended up where the battles put it.
func (field *battlefield) carryOut(start *state.State, given map[godip.Province]godip.Adjudicator) (*state.State, error) {
	results := maps.Clone(given)
	for _, one := range field.fighters {
		if one.to == "" {
			continue
		}
		_, key, _ := field.judge.Order(one.at)
		results[key] = decidedMove{given[key], one.reason, one.standoff}
	}
	judge, err := withOrders(start, results)
	if err != nil {
		return nil, err
	}
	if err := judge.Next(); err != nil {
		return nil, err
	}
	standing := 0
	for _, one := range field.fighters {
		if one.lostTo != nil {
			continue
		}
		standing++
		place := one.at
		if one.moved {
			place = one.to
		}
		if judge.Units()[place] != one.unit {
			return nil, fmt.Errorf("slagene ga en umulig stilling ved %q", place)
		}
	}
	if standing != len(judge.Units()) {
		return nil, fmt.Errorf("slagene ga en umulig stilling: %d enheter i stedet for %d", len(judge.Units()), standing)
	}
	return judge, nil
}
