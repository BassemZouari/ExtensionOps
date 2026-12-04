"""Pure test policy: only explicitly transient native observations may repeat."""

def doctor_connection_retryable(connection, transient):
    if connection["state"]=="connected_observed":
        return connection.get("recorded_host_process")=="image_matches"
    return connection["state"] in transient
