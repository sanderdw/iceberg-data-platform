from ml.tickets import RunTickets, ThreadOwners


def test_tickets_and_threads():
    tickets = RunTickets(ttl=60)
    ticket = tickets.issue("session", "sub")
    assert tickets.resolve(ticket) == ("session", "sub") and tickets.resolve("x") is None
    threads = ThreadOwners()
    assert threads.claim("t", "a") and threads.claim("t", "a") and not threads.claim("t", "b")


def test_nobody_pushes_out_someone_elses_thread():
    threads = ThreadOwners(per_person=3)
    assert threads.claim("mine", "a")
    assert all(threads.claim(f"spam-{n}", "b") for n in range(100))
    assert not threads.claim("mine", "b") and threads.claim("mine", "a")
    # Only a person's own oldest thread makes room.
    assert all(threads.claim(f"new-{n}", "a") for n in range(3))
    assert threads.claim("mine", "b")
