# SP Event

`EventColumns` and `EventMemberColumns` map one persistent Event and its
device plus Observation references. `EventStore` creates that identity,
rejects demotion and membership removal, and treats an identical revision as
unchanged. The integer row id is only the list snapshot boundary. `event_id`
stays the same when membership grows or the state becomes `promoted`.

The analysis object is opaque JSON. SP does not score, localize, or decide
which stored Event a new result belongs to. The consumer matches results and
then calls `create` or `apply`.

Membership uses the platform device id and Observation id. A product that
still calls the device id `node_id` maps that value at its boundary. This
package does not copy Observation reports.

List pages use the same integer snapshot pagination as SP Observation.

The Clean Consumer test installs the built wheel and uses a disposable
non-acoustic sensor database.
