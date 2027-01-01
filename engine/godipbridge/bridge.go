package bridge

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/zond/godip"
	"github.com/zond/godip/graph"
	"github.com/zond/godip/orders"
	"github.com/zond/godip/state"
	"github.com/zond/godip/variants/classical"
)

type MapDefinition struct {
	SchemaVersion int          `json:"schema_version"`
	ID            string       `json:"id"`
	Version       int          `json:"version"`
	Regions       []Region     `json:"regions"`
	Connections   []Connection `json:"connections"`
}

type Region struct {
	ID           string   `json:"id"`
	Name         string   `json:"name"`
	Terrain      string   `json:"terrain"`
	SupplyCenter bool     `json:"supply_center,omitempty"`
	Coasts       []string `json:"coasts,omitempty"`
}

type Connection struct {
	From  string   `json:"from"`
	To    string   `json:"to"`
	Modes []string `json:"modes"`
}

// SetupDefinition is how a game begins. Homes can give the same centre to
// several countries (shared_homes.go).
type SetupDefinition struct {
	ID            string              `json:"id"`
	MapID         string              `json:"map_id"`
	MapVersion    int                 `json:"map_version"`
	Nations       []string            `json:"nations"`
	Homes         map[string][]string `json:"homes"`
	SupplyCenters map[string]string   `json:"supply_centers,omitempty"`
	Units         []StartingUnit      `json:"units,omitempty"`
}

type StartingUnit struct {
	Region string `json:"region"`
	Nation string `json:"nation"`
	Type   string `json:"type"`
}

type Phase struct {
	Year   int    `json:"year"`
	Season string `json:"season"`
	Type   string `json:"type"`
}

type Unit struct {
	Nation string `json:"nation"`
	Type   string `json:"type"`
}

type Position struct {
	Phase         Phase                      `json:"phase"`
	Units         map[string]Unit            `json:"units"`
	SupplyCenters map[string]string          `json:"supply_centers"`
	Dislodged     map[string]Unit            `json:"dislodged,omitempty"`
	Dislodgers    map[string]string          `json:"dislodgers,omitempty"`
	Bounces       map[string]map[string]bool `json:"bounces,omitempty"`
}

type Order struct {
	Kind          string `json:"kind"`
	From          string `json:"from"`
	To            string `json:"to,omitempty"`
	SupportedFrom string `json:"supported_from,omitempty"`
	Target        string `json:"target,omitempty"`
	UnitType      string `json:"unit_type,omitempty"`
}

type Request struct {
	Position   *Position           `json:"position,omitempty"`
	Orders     []Order             `json:"orders"`
	CoredHomes map[string][]string `json:"cored_homes,omitempty"`
	// RevokedHomes lists original home centres whose build right another
	// country has taken over by coring (Imperial Diplomacy). Absent means none.
	RevokedHomes map[string][]string `json:"revoked_homes,omitempty"`
}

type Result struct {
	Position
	Resolutions      map[string]string `json:"resolutions,omitempty"`
	Validations      map[string]string `json:"validations,omitempty"`
	OrderValidations []string          `json:"order_validations,omitempty"`
}

type bundle struct {
	board      MapDefinition
	setup      SetupDefinition
	regions    map[string]Region
	locations  map[string]bool
	homeOwners map[string][]string
	initialSCs map[string]string
	nations    map[string]bool
}

func LoadMap(mapJSON, setupJSON []byte, position *Position) (*state.State, error) {
	data, err := loadBundle(mapJSON, setupJSON)
	if err != nil {
		return nil, err
	}
	boardGraph, err := buildGraph(data)
	if err != nil {
		return nil, err
	}

	phaseInput := Phase{Year: 1901, Season: string(godip.Spring), Type: string(godip.Movement)}
	if position != nil {
		phaseInput = position.Phase
	}
	if phaseInput.Year == 0 {
		phaseInput.Year = 1901
	}
	if phaseInput.Season == "" {
		phaseInput.Season = string(godip.Spring)
	}
	if phaseInput.Type == "" {
		phaseInput.Type = string(godip.Movement)
	}
	currentPhase, err := parsePhase(phaseInput)
	if err != nil {
		return nil, err
	}

	units := make(map[godip.Province]godip.Unit)
	centers := make(map[godip.Province]godip.Nation)
	dislodged := make(map[godip.Province]godip.Unit)
	dislodgers := make(map[godip.Province]godip.Province)
	bounces := make(map[godip.Province]map[godip.Province]bool)
	if position == nil || position.Units == nil {
		for _, unit := range data.setup.Units {
			units[godip.Province(unit.Region)] = godip.Unit{Type: godip.UnitType(unit.Type), Nation: godip.Nation(unit.Nation)}
		}
	} else {
		for region, unit := range position.Units {
			units[godip.Province(region)] = godip.Unit{Type: godip.UnitType(unit.Type), Nation: godip.Nation(unit.Nation)}
		}
	}

	centerData := data.initialSCs
	if position != nil && position.SupplyCenters != nil {
		centerData = position.SupplyCenters
	}
	for region, nation := range centerData {
		centers[godip.Province(region)] = godip.Nation(nation)
	}

	if position != nil {
		for region, unit := range position.Dislodged {
			dislodged[godip.Province(region)] = godip.Unit{Type: godip.UnitType(unit.Type), Nation: godip.Nation(unit.Nation)}
		}
		for source, target := range position.Dislodgers {
			dislodgers[godip.Province(source)] = godip.Province(target)
		}
		for destination, sources := range position.Bounces {
			bounces[godip.Province(destination)] = make(map[godip.Province]bool, len(sources))
			for source, bounced := range sources {
				bounces[godip.Province(destination)][godip.Province(source)] = bounced
			}
		}
	}

	if err := validatePosition(data, units, centers, dislodged, dislodgers, bounces); err != nil {
		return nil, err
	}
	judge := state.New(boardGraph, currentPhase, classical.BackupRule, nil, nil)
	return judge.Load(units, centers, dislodged, dislodgers, bounces, make(map[godip.Province]godip.Adjudicator)), nil
}

// Initialize loads the starting position without resolving orders or advancing a phase.
func Initialize(mapJSON, setupJSON []byte) (Result, error) {
	judge, err := LoadMap(mapJSON, setupJSON, nil)
	if err != nil {
		return Result{}, err
	}
	return resultFromState(judge), nil
}

// Validate checks order legality without resolving a phase or revealing orders.
func Validate(mapJSON, setupJSON []byte, request Request) (Result, error) {
	judge, err := LoadMap(mapJSON, setupJSON, request.Position)
	if err != nil {
		return Result{}, err
	}
	if err := validateBuildRights(judge, request); err != nil {
		return Result{}, err
	}
	result := resultFromState(judge)
	result.Validations = make(map[string]string)
	for _, input := range request.Orders {
		order, err := makeOrderWithCoredHomes(input, judge, request.CoredHomes, request.RevokedHomes)
		if err != nil {
			return Result{}, err
		}
		order = protectBlockedOrder(order, judge.Graph())
		_, err = order.Validate(judge)
		status := "OK"
		if err == nil {
			result.Validations[input.From] = "OK"
		} else {
			result.Validations[input.From] = err.Error()
			status = err.Error()
		}
		result.OrderValidations = append(result.OrderValidations, status)
	}
	return result, nil
}

func Resolve(mapJSON, setupJSON []byte, request Request) (Result, error) {
	judge, err := LoadMap(mapJSON, setupJSON, request.Position)
	if err != nil {
		return Result{}, err
	}
	if err := validateBuildRights(judge, request); err != nil {
		return Result{}, err
	}
	for _, input := range request.Orders {
		order, err := makeOrderWithCoredHomes(input, judge, request.CoredHomes, request.RevokedHomes)
		if err != nil {
			return Result{}, err
		}
		order = protectBlockedOrder(order, judge.Graph())
		if err := judge.SetOrder(godip.Province(input.From), order); err != nil {
			return Result{}, err
		}
	}
	if err := judge.Next(); err != nil {
		return Result{}, err
	}
	return resultFromState(judge), nil
}

func loadBundle(mapJSON, setupJSON []byte) (bundle, error) {
	board, err := decodeJSON[MapDefinition](mapJSON)
	if err != nil {
		return bundle{}, fmt.Errorf("kart-JSON: %w", err)
	}
	setup, err := decodeJSON[SetupDefinition](setupJSON)
	if err != nil {
		return bundle{}, fmt.Errorf("oppsett-JSON: %w", err)
	}
	data := bundle{
		board:      board,
		setup:      setup,
		regions:    make(map[string]Region),
		locations:  make(map[string]bool),
		homeOwners: make(map[string][]string),
		initialSCs: make(map[string]string),
		nations:    make(map[string]bool),
	}
	if board.SchemaVersion != 1 || !validID(board.ID) || board.Version < 1 {
		return bundle{}, fmt.Errorf("kartet må ha schema_version 1, gyldig id og versjon >= 1")
	}
	if setup.ID == "" || setup.MapID != board.ID || setup.MapVersion != board.Version {
		return bundle{}, fmt.Errorf("startoppsettet må vise til samme kart-id og kartversjon")
	}
	if len(board.Regions) == 0 {
		return bundle{}, fmt.Errorf("kartet må ha minst én region")
	}
	for _, region := range board.Regions {
		if !validID(region.ID) {
			return bundle{}, fmt.Errorf("ugyldig region-id %q", region.ID)
		}
		if _, exists := data.regions[region.ID]; exists {
			return bundle{}, fmt.Errorf("region-id %q forekommer flere ganger", region.ID)
		}
		if region.Terrain != "land" && region.Terrain != "sea" && region.Terrain != "coast" && region.Terrain != "blocked" {
			return bundle{}, fmt.Errorf("region %q har ukjent terrain %q", region.ID, region.Terrain)
		}
		if (region.Terrain == "sea" || region.Terrain == "blocked") && region.SupplyCenter {
			return bundle{}, fmt.Errorf("sjø eller blokkert region %q kan ikke være forsyningssenter", region.ID)
		}
		if region.Terrain != "coast" && len(region.Coasts) > 0 {
			return bundle{}, fmt.Errorf("bare kystregioner kan ha separate kyster: %q", region.ID)
		}
		data.regions[region.ID] = region
		data.locations[region.ID] = true
		seenCoasts := make(map[string]bool)
		for _, coast := range region.Coasts {
			if region.Terrain != "coast" || !validID(coast) || seenCoasts[coast] {
				return bundle{}, fmt.Errorf("ugyldig eller gjentatt kyst %q på %q", coast, region.ID)
			}
			seenCoasts[coast] = true
			data.locations[region.ID+"/"+coast] = true
		}
	}
	if len(setup.Nations) < 2 {
		return bundle{}, fmt.Errorf("startoppsettet må ha minst to land")
	}
	for _, nation := range setup.Nations {
		if nation == "" || nation == string(godip.Neutral) || data.nations[nation] {
			return bundle{}, fmt.Errorf("ugyldig eller gjentatt land %q", nation)
		}
		data.nations[nation] = true
	}
	for nation := range setup.Homes {
		if !data.nations[nation] {
			return bundle{}, fmt.Errorf("hjemsentre viser til ukjent land %q", nation)
		}
	}
	for _, nation := range setup.Nations {
		if len(setup.Homes[nation]) == 0 {
			return bundle{}, fmt.Errorf("landet %q må ha minst ett hjemmesenter", nation)
		}
		for _, regionID := range setup.Homes[nation] {
			region, exists := data.regions[regionID]
			if !exists || !region.SupplyCenter {
				return bundle{}, fmt.Errorf("hjemregion %q for %q er ikke et forsyningssenter", regionID, nation)
			}
			if !slices.Contains(data.homeOwners[regionID], nation) {
				data.homeOwners[regionID] = append(data.homeOwners[regionID], nation)
			}
		}
	}
	for regionID, region := range data.regions {
		if region.SupplyCenter {
			// Nobody owns a shared home centre before the setup says who does.
			data.initialSCs[regionID] = string(godip.Neutral)
			if owners := data.homeOwners[regionID]; len(owners) == 1 {
				data.initialSCs[regionID] = owners[0]
			}
		}
	}
	for regionID, owner := range setup.SupplyCenters {
		region, exists := data.regions[regionID]
		if !exists || !region.SupplyCenter {
			return bundle{}, fmt.Errorf("forsyningssenter %q finnes ikke på kartet", regionID)
		}
		if owner != string(godip.Neutral) && !data.nations[owner] {
			return bundle{}, fmt.Errorf("senter %q eies av ukjent land %q", regionID, owner)
		}
		data.initialSCs[regionID] = owner
	}
	if err := validateConnections(data); err != nil {
		return bundle{}, err
	}
	occupied := make(map[string]bool)
	for _, unit := range setup.Units {
		if !data.nations[unit.Nation] || !validUnitType(unit.Type) || !validUnitLocation(data, unit.Region, unit.Type) {
			return bundle{}, fmt.Errorf("ugyldig startenhet ved %q", unit.Region)
		}
		base := string(godip.Province(unit.Region).Super())
		if occupied[base] {
			return bundle{}, fmt.Errorf("flere startenheter i samme region %q er ikke støttet", base)
		}
		occupied[base] = true
	}
	return data, nil
}

func validateConnections(data bundle) error {
	seen := make(map[string]bool)
	for _, connection := range data.board.Connections {
		if connection.From == connection.To || !data.locations[connection.From] || !data.locations[connection.To] {
			return fmt.Errorf("forbindelsen %q -> %q viser til ugyldig region/kyst", connection.From, connection.To)
		}
		if len(connection.Modes) == 0 {
			return fmt.Errorf("forbindelsen %q -> %q mangler modes", connection.From, connection.To)
		}
		fromTerrain := terrainForLocation(data, connection.From)
		toTerrain := terrainForLocation(data, connection.To)
		if fromTerrain == "blocked" || toTerrain == "blocked" {
			return fmt.Errorf("forbindelsen %q -> %q går via et blokkert område", connection.From, connection.To)
		}
		for _, mode := range connection.Modes {
			keyParts := []string{connection.From, connection.To, mode}
			if connection.From > connection.To {
				keyParts[0], keyParts[1] = connection.To, connection.From
			}
			key := strings.Join(keyParts, "|")
			if seen[key] {
				return fmt.Errorf("forbindelsen %q -> %q er gjentatt", connection.From, connection.To)
			}
			seen[key] = true
			switch mode {
			case "army":
				if !canArmy(fromTerrain, connection.From, data) || !canArmy(toTerrain, connection.To, data) {
					return fmt.Errorf("hærforbindelsen %q -> %q går via sjø eller kystdel", connection.From, connection.To)
				}
			case "fleet":
				if !canFleet(fromTerrain, connection.From, data) || !canFleet(toTerrain, connection.To, data) {
					return fmt.Errorf("flåteforbindelsen %q -> %q går via land eller udefinert kyst", connection.From, connection.To)
				}
			default:
				return fmt.Errorf("ukjent forbindelsestype %q", mode)
			}
		}
	}
	return nil
}

func buildGraph(data bundle) (godip.Graph, error) {
	boardGraph := graph.New()
	shared := make(map[godip.Province][]godip.Nation)
	for _, region := range data.board.Regions {
		node := boardGraph.Prov(godip.Province(region.ID))
		switch region.Terrain {
		case "blocked":
			// Retain a visible-map ID, but never give it movement flags or SC.
		case "land":
			node.Flag(godip.Land)
		case "sea":
			node.Flag(godip.Sea)
		case "coast":
			if len(region.Coasts) > 0 {
				// A fleet must occupy a named coast, never the common army node.
				node.Flag(godip.Land)
			} else {
				node.Flag(godip.Coast...)
			}
		}
		if region.SupplyCenter {
			node.SC(godip.Neutral)
			owners := data.homeOwners[region.ID]
			if len(owners) > 0 {
				node.SC(godip.Nation(owners[0]))
			}
			if len(owners) > 1 {
				for _, owner := range owners {
					shared[godip.Province(region.ID)] = append(shared[godip.Province(region.ID)], godip.Nation(owner))
				}
			}
		}
		for _, coast := range region.Coasts {
			boardGraph.Prov(godip.Province(region.ID + "/" + coast)).Flag(godip.Sea)
		}
	}
	// A map can have the way for armies and the way for fleets between the same
	// two places on a line each: a connection that the map maker adds by hand
	// becomes a line of its own. GoDip only remembers the last line it is given.
	type way struct{ from, to string }
	flags := make(map[way][]godip.Flag)
	for _, connection := range data.board.Connections {
		for _, mode := range connection.Modes {
			flag := godip.Sea
			if mode == "army" {
				flag = godip.Land
			}
			for _, one := range []way{{connection.From, connection.To}, {connection.To, connection.From}} {
				flags[one] = append(flags[one], flag)
			}
		}
	}
	for one, both := range flags {
		boardGraph.Prov(godip.Province(one.from)).Conn(godip.Province(one.to), both...)
	}
	if len(shared) > 0 {
		return sharedHomes{Graph: boardGraph, countries: shared}, nil
	}
	return boardGraph, nil
}

func validatePosition(data bundle, units map[godip.Province]godip.Unit, centers map[godip.Province]godip.Nation, dislodged map[godip.Province]godip.Unit, dislodgers map[godip.Province]godip.Province, bounces map[godip.Province]map[godip.Province]bool) error {
	occupied := make(map[godip.Province]bool)
	for regionID, unit := range units {
		if !data.nations[string(unit.Nation)] || !validUnitType(string(unit.Type)) || !validUnitLocation(data, string(regionID), string(unit.Type)) {
			return fmt.Errorf("ugyldig enhet ved %q", regionID)
		}
		if occupied[regionID.Super()] {
			return fmt.Errorf("flere enheter i samme region %q er ikke støttet", regionID.Super())
		}
		occupied[regionID.Super()] = true
	}
	for regionID, nation := range centers {
		region, exists := data.regions[string(regionID)]
		if !exists || !region.SupplyCenter || (nation != godip.Neutral && !data.nations[string(nation)]) {
			return fmt.Errorf("ugyldig forsyningssenter i posisjon: %q", regionID)
		}
	}
	occupied = make(map[godip.Province]bool)
	for regionID, unit := range dislodged {
		if !data.nations[string(unit.Nation)] || !validUnitType(string(unit.Type)) || !validUnitLocation(data, string(regionID), string(unit.Type)) {
			return fmt.Errorf("ugyldig fordreven enhet ved %q", regionID)
		}
		if occupied[regionID.Super()] {
			return fmt.Errorf("flere fordrevne enheter i samme region %q er ikke støttet", regionID.Super())
		}
		occupied[regionID.Super()] = true
	}
	for source, target := range dislodgers {
		if !playableLocation(data, string(source)) || !playableLocation(data, string(target)) {
			return fmt.Errorf("ugyldig dislodger-forbindelse %q -> %q", source, target)
		}
	}
	for destination, sources := range bounces {
		if !playableLocation(data, string(destination)) {
			return fmt.Errorf("ukjent bounce-mål %q", destination)
		}
		for source := range sources {
			if !playableLocation(data, string(source)) {
				return fmt.Errorf("ukjent bounce-kilde %q", source)
			}
		}
	}
	return nil
}

// supportMove uses the same public convoy exclusion as GoDip's Support.Options.
// v0.6.5 Support.Validate also accepts a convoy that would need the supporting
// fleet itself. Such a fleet cannot support and convoy at the same time. This
// wrapper is used during both candidate validation and actual adjudication;
// it never inspects another player's submitted orders.
type supportMove struct {
	godip.Adjudicator
}

func (order supportMove) Validate(v godip.Validator) (godip.Nation, error) {
	nation, err := order.Adjudicator.Validate(v)
	if err != nil {
		return nation, err
	}
	targets := order.Targets()
	supported, source, found := v.Unit(targets[1])
	if !found || supported.Type != godip.Army {
		return nation, nil
	}
	_, supporter, _ := v.Unit(targets[0])
	for _, destination := range v.Graph().Coasts(targets[2]) {
		for _, possibleSource := range orders.PossibleMovesUnit(v, godip.Army, destination, true, true, &supporter) {
			if possibleSource.Super() == source.Super() {
				return nation, nil
			}
		}
	}
	return "", godip.ErrIllegalSupportMove
}

// Adjudicate also lets an army break the support when it comes by sea to a
// province it could have walked to. GoDip v0.6.5 looks for the way across, but
// stops at the short way over land, and then thinks that there is no convoy.
func (order supportMove) Adjudicate(r godip.Resolver) error {
	if err := order.Adjudicator.Adjudicate(r); err != nil {
		return err
	}
	targets := order.Targets()
	supporter, _, _ := r.Unit(targets[0])
	breakers, _, _ := r.Find(func(from godip.Province, attack godip.Order, unit *godip.Unit) bool {
		if attack == nil || unit == nil || unit.Nation == supporter.Nation || attack.Type() != godip.Move ||
			attack.Targets()[1].Super() != targets[0].Super() || from.Super() == targets[2].Super() || !orders.MustConvoy(r, from) {
			return false
		}
		// Not by the fleets that this support helps to attack, and all the fleets must get it across.
		filter := orders.ConvoyPathFilter{Validator: r, Source: from, Destination: attack.Targets()[1],
			VerifyConvoyOrders: true, MinLengthAtDestination: 1, AvoidProvince: &targets[2]}
		if len(orders.ConvoyPathFinder{ConvoyPathFilter: filter}.Any()) < 2 {
			return false
		}
		filter.ResolveConvoys, filter.AvoidProvince = true, nil
		return len(orders.ConvoyPathFinder{ConvoyPathFilter: filter}.Any()) > 1
	})
	if len(breakers) > 0 {
		return godip.ErrSupportBroken{Province: breakers[0]}
	}
	return nil
}

// faceToFace is a move that may meet a unit coming the other way. Every support
// for that unit counts in its defence, also from the country that moves here:
// such help cannot drive the mover away, but it can stop it (DATC 3.0, chapter
// 5, «defend strength»). GoDip v0.6.5 leaves it out and lets the move succeed.
type faceToFace struct {
	godip.Adjudicator
}

func (order faceToFace) Adjudicate(r godip.Resolver) error {
	if err := order.Adjudicator.Adjudicate(r); err != nil || r.Phase().Type() != godip.Movement {
		return err
	}
	from, to := order.Targets()[0], order.Targets()[1]
	other, _, found := r.Unit(to)
	if !found {
		return nil
	}
	theirs, _, found := r.Order(to)
	if !found || theirs.Type() != godip.Move || theirs.Targets()[1].Super() != from.Super() ||
		orders.MustConvoy(r, from) || orders.MustConvoy(r, theirs.Targets()[0]) {
		return nil
	}
	attack := orders.MoveSupport(r, from, to, []godip.Nation{other.Nation})
	if orders.MoveSupport(r, theirs.Targets()[0], theirs.Targets()[1], nil) >= attack {
		return godip.ErrBounce{Province: to}
	}
	return nil
}

// accessibleOrder prevents all order roles (including support and convoy
// targets) from involving inert map provinces. It is shared by candidate
// validation and real phase resolution, so crafted JSON cannot bypass it.
type accessibleOrder struct {
	godip.Adjudicator
}

func (order accessibleOrder) Validate(v godip.Validator) (godip.Nation, error) {
	for _, target := range order.Targets() {
		flags := v.Graph().Flags(target)
		if v.Graph().Has(target) && !flags[godip.Land] && !flags[godip.Sea] {
			return "", fmt.Errorf("blokkert område %q kan ikke brukes i ordre", target)
		}
	}
	return order.Adjudicator.Validate(v)
}

func protectBlockedOrder(order godip.Adjudicator, board godip.Graph) godip.Adjudicator {
	for _, target := range order.Targets() {
		flags := board.Flags(target)
		if board.Has(target) && !flags[godip.Land] && !flags[godip.Sea] {
			return accessibleOrder{order}
		}
	}
	// GoDip compares build-order object identity during duplicate-build checks.
	// Keep ordinary orders intact instead of wrapping every order.
	return order
}

// Completed cores add build rights without transferring original home centers.
// In particular, graph homes still determine classical automatic disband order.
func validateCoredHomes(judge *state.State, homes map[string][]string) error {
	nations := make(map[string]bool)
	for _, nation := range judge.Graph().Nations() {
		nations[string(nation)] = true
	}
	for nation, locations := range homes {
		if !nations[nation] {
			return fmt.Errorf("coring viser til ukjent land %q", nation)
		}
		seen := make(map[string]bool)
		for _, location := range locations {
			province := godip.Province(location)
			if province != province.Super() || !judge.Graph().Has(province) || judge.Graph().SC(province) == nil || !judge.Graph().Flags(province)[godip.Land] || seen[location] {
				return fmt.Errorf("ugyldig eller gjentatt coring-hjemmesenter %q", location)
			}
			seen[location] = true
		}
	}
	return nil
}

// validateBuildRights applies the same strict checks to earned and revoked
// build rights: known nations, unique land/coast supply-centre provinces only.
func validateBuildRights(judge *state.State, request Request) error {
	if err := validateCoredHomes(judge, request.CoredHomes); err != nil {
		return err
	}
	return validateCoredHomes(judge, request.RevokedHomes)
}

// revokedBuild rejects a build on an original home centre whose right another
// country took over by coring. GoDip deletes orders that fail validation
// before adjudication, so this holds for candidate checks and real phases.
type revokedBuild struct {
	godip.Adjudicator
}

func (order revokedBuild) Validate(v godip.Validator) (godip.Nation, error) {
	return "", godip.ErrHostileSupplyCenter
}

func makeOrderWithCoredHomes(input Order, judge *state.State, homes, revoked map[string][]string) (godip.Adjudicator, error) {
	if input.Kind == "build" && validUnitType(input.UnitType) {
		province := godip.Province(input.From)
		if owner, _, exists := judge.SupplyCenter(province); exists {
			// An earned core of the builder wins: re-coring restores a right.
			for _, location := range homes[string(owner)] {
				if location == string(province.Super()) {
					return orders.BuildAnywhere(province, godip.UnitType(input.UnitType), time.Now()), nil
				}
			}
			for _, location := range revoked[string(owner)] {
				if location == string(province.Super()) {
					order, err := makeOrder(input)
					if err != nil {
						return nil, err
					}
					return revokedBuild{order}, nil
				}
			}
			// The owner is one of the countries that share this home centre.
			if isSharedHome(judge.Graph(), province, owner) {
				return orders.BuildAnywhere(province, godip.UnitType(input.UnitType), time.Now()), nil
			}
		}
	}
	return makeOrder(input)
}

func makeOrder(input Order) (godip.Adjudicator, error) {
	from := godip.Province(input.From)
	switch input.Kind {
	case "move", "retreat":
		return faceToFace{orders.Move(from, godip.Province(input.To))}, nil
	case "move_via_convoy":
		return faceToFace{orders.Move(from, godip.Province(input.To)).ViaConvoy()}, nil
	case "convoy":
		return orders.Convoy(from, godip.Province(input.SupportedFrom), godip.Province(input.To)), nil
	case "support_move":
		return supportMove{orders.SupportMove(from, godip.Province(input.SupportedFrom), godip.Province(input.To))}, nil
	case "support_hold":
		return orders.SupportHold(from, godip.Province(input.Target)), nil
	case "hold":
		return orders.Hold(from), nil
	case "build":
		if !validUnitType(input.UnitType) {
			return nil, fmt.Errorf("ukjent enhetstype %q", input.UnitType)
		}
		return orders.Build(from, godip.UnitType(input.UnitType), time.Now()), nil
	case "disband":
		return orders.Disband(from, time.Now()), nil
	default:
		return nil, fmt.Errorf("ukjent ordretype %q", input.Kind)
	}
}

func resultFromState(judge *state.State) Result {
	units, centers, dislodged, dislodgers, bounces, resolutions := judge.Dump()
	position := Position{
		Phase: Phase{
			Year:   judge.Phase().Year(),
			Season: string(judge.Phase().Season()),
			Type:   string(judge.Phase().Type()),
		},
		Units:         make(map[string]Unit, len(units)),
		SupplyCenters: make(map[string]string, len(centers)),
		Dislodged:     make(map[string]Unit, len(dislodged)),
		Dislodgers:    make(map[string]string, len(dislodgers)),
		Bounces:       make(map[string]map[string]bool, len(bounces)),
	}
	for region, unit := range units {
		position.Units[string(region)] = Unit{Nation: string(unit.Nation), Type: string(unit.Type)}
	}
	for region, nation := range centers {
		position.SupplyCenters[string(region)] = string(nation)
	}
	for region, unit := range dislodged {
		position.Dislodged[string(region)] = Unit{Nation: string(unit.Nation), Type: string(unit.Type)}
	}
	for source, target := range dislodgers {
		position.Dislodgers[string(source)] = string(target)
	}
	for destination, sources := range bounces {
		position.Bounces[string(destination)] = make(map[string]bool, len(sources))
		for source, bounced := range sources {
			position.Bounces[string(destination)][string(source)] = bounced
		}
	}
	resolutionData := make(map[string]string, len(resolutions))
	for region, resolution := range resolutions {
		if resolution == nil {
			resolutionData[string(region)] = "OK"
		} else {
			resolutionData[string(region)] = resolution.Error()
		}
	}
	return Result{Position: position, Resolutions: resolutionData}
}

func parsePhase(input Phase) (godip.Phase, error) {
	if input.Year < 1 || (input.Season != string(godip.Spring) && input.Season != string(godip.Fall)) {
		return nil, fmt.Errorf("ugyldig faseår eller årstid")
	}
	phaseType := godip.PhaseType(input.Type)
	if phaseType != godip.Movement && phaseType != godip.Retreat && phaseType != godip.Adjustment {
		return nil, fmt.Errorf("ukjent fasetype %q", input.Type)
	}
	return classical.NewPhase(input.Year, godip.Season(input.Season), phaseType), nil
}

func validUnitType(value string) bool {
	return value == string(godip.Army) || value == string(godip.Fleet)
}

func validUnitLocation(data bundle, location, unitType string) bool {
	if !data.locations[location] {
		return false
	}
	terrain := terrainForLocation(data, location)
	if unitType == string(godip.Army) {
		return terrain == "land" || (terrain == "coast" && !strings.Contains(location, "/"))
	}
	return unitType == string(godip.Fleet) && canFleet(terrain, location, data)
}

func playableLocation(data bundle, location string) bool {
	return data.locations[location] && terrainForLocation(data, location) != "blocked"
}

func terrainForLocation(data bundle, location string) string {
	if region, exists := data.regions[location]; exists {
		return region.Terrain
	}
	parts := strings.Split(location, "/")
	if len(parts) == 2 {
		if region, exists := data.regions[parts[0]]; exists && region.Terrain == "coast" {
			for _, coast := range region.Coasts {
				if coast == parts[1] {
					return "coast-part"
				}
			}
		}
	}
	return ""
}

func canArmy(terrain, location string, data bundle) bool {
	return !strings.Contains(location, "/") && (terrain == "land" || terrain == "coast")
}

func canFleet(terrain, location string, data bundle) bool {
	if terrain == "sea" || terrain == "coast-part" {
		return true
	}
	if terrain == "coast" && !strings.Contains(location, "/") {
		return len(data.regions[location].Coasts) == 0
	}
	return false
}

func validID(value string) bool {
	if value == "" || !asciiLetterOrDigit(value[0]) {
		return false
	}
	for index := 1; index < len(value); index++ {
		character := value[index]
		if (character < 'a' || character > 'z') && (character < '0' || character > '9') && character != '_' && character != '-' {
			return false
		}
	}
	return true
}

func asciiLetterOrDigit(character byte) bool {
	return (character >= 'a' && character <= 'z') || (character >= '0' && character <= '9')
}

func decodeJSON[T any](data []byte) (T, error) {
	var result T
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&result); err != nil {
		return result, err
	}
	var extra any
	if err := decoder.Decode(&extra); err != io.EOF {
		if err == nil {
			return result, fmt.Errorf("JSON inneholder mer enn ett dokument")
		}
		return result, err
	}
	return result, nil
}

func sortedRegionIDs(values map[string]bool) []string {
	result := make([]string, 0, len(values))
	for value := range values {
		result = append(result, value)
	}
	sort.Strings(result)
	return result
}
