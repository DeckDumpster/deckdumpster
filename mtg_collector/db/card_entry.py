"""What the card-entry dropdown's rows carry beyond the name (sp-0xolvf)."""


def owned_copies(conn, oracle_ids):
    """Copies the caller owns of these cards: {oracle_id: {printing_id: count}}, every
    card present."""
    owned = {oracle_id: {} for oracle_id in oracle_ids}
    if not owned:
        return owned
    # Driven from printings, and `+` keeps the status term off its index: with no ANALYZE
    # SQLite would otherwise rescan every owned copy once per printing.
    rows = conn.execute(
        f"""SELECT p.oracle_id, p.printing_id, COUNT(*) FROM printings p
             CROSS JOIN collection col ON col.printing_id = p.printing_id
             WHERE p.oracle_id IN ({','.join('?' * len(owned))}) AND +col.status = 'owned'
             GROUP BY p.printing_id""",
        list(owned),
    )
    for oracle_id, printing_id, count in rows:
        owned[oracle_id][printing_id] = count
    return owned


def shown_printing(conn, oracle_id, owned):
    """The printing whose image stands for a card: one the caller owns, else the newest
    paper one."""
    printings = conn.execute(
        """SELECT p.printing_id, p.set_code, p.collector_number, p.image_uri
             FROM printings p JOIN sets s ON s.set_code = p.set_code
            WHERE p.oracle_id = ?
            ORDER BY s.digital, s.released_at DESC, p.printing_id""",
        (oracle_id,),
    ).fetchall()
    return next((p for p in printings if p["printing_id"] in owned), printings[0])
