# Checking a broker adapter

Import `trading-india/multi-broker-trading-gateway/adapter` from a module that depends on this project. Implement the four methods on `adapter.Adapter` and add a compile-time assertion in your adapter package.

```go
var _ adapter.Adapter = (*Broker)(nil)
```

Run the pure contract checks on recorded synthetic outputs. The same checks validate the gateway's configured capabilities, normalized profiles and cumulative execution reports. A provider whose request may already have been accepted must return an ambiguous ack and the unknown-outcome error.

```go
if err := adapter.CheckCapability(capability); err != nil {
    t.Fatal(err)
}
if err := adapter.CheckProfile(capability, profile); err != nil {
    t.Fatal(err)
}
if err := adapter.CheckReport(report, orderQuantity); err != nil {
    t.Fatal(err)
}
```

The executable's broker registry is compiled in. To integrate another implementation, register it in the service constructor and exercise the mock-transport and restart suites. [SDK conformance tests](../adapter/contract_test.go)
