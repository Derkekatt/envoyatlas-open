package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"

	"diplomacy-nettside/godipbridge"
)

type envelope struct {
	Operation    string              `json:"operation,omitempty"`
	Map          json.RawMessage     `json:"map"`
	Setup        json.RawMessage     `json:"setup"`
	Position     *bridge.Position    `json:"position,omitempty"`
	Orders       []bridge.Order      `json:"orders"`
	CoredHomes   map[string][]string `json:"cored_homes,omitempty"`
	RevokedHomes map[string][]string `json:"revoked_homes,omitempty"`
	Simulation   *bridge.Simulation  `json:"simulation,omitempty"`
	// Answers belongs to the operation "battles" only.
	Answers *bridge.BattleAnswers `json:"answers,omitempty"`
}

func main() {
	if err := run(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(input io.Reader, output io.Writer) error {
	decoder := json.NewDecoder(input)
	decoder.DisallowUnknownFields()
	var request envelope
	if err := decoder.Decode(&request); err != nil {
		return fmt.Errorf("les forespørselen: %w", err)
	}
	if len(request.Map) == 0 || len(request.Setup) == 0 {
		return fmt.Errorf("forespørselen må inneholde map og setup")
	}
	var extra any
	if err := decoder.Decode(&extra); err != io.EOF {
		if err == nil {
			return fmt.Errorf("forespørselen inneholder mer enn ett JSON-dokument")
		}
		return fmt.Errorf("les resten av forespørselen: %w", err)
	}
	if (request.Operation == "simulate") != (request.Simulation != nil) {
		return fmt.Errorf("bare simulate skal ha feltet simulation")
	}
	if (request.Operation == "battles") != (request.Answers != nil) {
		return fmt.Errorf("bare battles skal ha feltet answers")
	}
	var result any
	var err error
	switch request.Operation {
	case "initialize":
		if request.Position != nil || len(request.Orders) != 0 || len(request.CoredHomes) != 0 || len(request.RevokedHomes) != 0 {
			return fmt.Errorf("initialize kan ikke inneholde posisjon eller ordre")
		}
		result, err = bridge.Initialize(request.Map, request.Setup)
	case "", "resolve":
		result, err = bridge.Resolve(request.Map, request.Setup, bridge.Request{
			Position:     request.Position,
			Orders:       request.Orders,
			CoredHomes:   request.CoredHomes,
			RevokedHomes: request.RevokedHomes,
		})
	case "validate":
		result, err = bridge.Validate(request.Map, request.Setup, bridge.Request{
			Position:     request.Position,
			Orders:       request.Orders,
			CoredHomes:   request.CoredHomes,
			RevokedHomes: request.RevokedHomes,
		})
	case "simulate":
		result, err = bridge.Simulate(request.Map, request.Setup, bridge.Request{Position: request.Position}, *request.Simulation)
	case "battles":
		result, err = bridge.DecideBattles(request.Map, request.Setup, bridge.Request{
			Position: request.Position,
			Orders:   request.Orders,
		}, *request.Answers)
	default:
		return fmt.Errorf("ukjent operation %q", request.Operation)
	}
	if err != nil {
		return err
	}
	encoder := json.NewEncoder(output)
	if request.Simulation == nil {
		encoder.SetIndent("", "  ")
	}
	return encoder.Encode(result)
}
