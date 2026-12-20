error_messages = {
    "db_insert_failed": "The data could not be saved. Please try again in a few minutes.",
    "db_select_failed": "Temporary database issues. Please refresh the page.",
    "db_update_failed": "The site status could not be updated. Please try again.",
    "db_delete_failed": "The site could not be deleted. Please try again.",
    "site_not_found": "That page was not found.",
    "total_links_reached": "The limit of 50 sites has been reached.",
    "total_active_links_reached": "No more than 5 websites can be active at the same time.",
    "invalid_url": "Invalid website address.",
    "empty_url": "Please enter a website address.",
    "url_too_long": "The website address is too long.",
    "invalid_scheme": "Invalid website scheme.",
    "unsafe_url": "This website address cannot be scanned.",
    "site_already_exists": "This website has already been added.",
    "geolocation_rate_limited": "Location lookup is temporarily unavailable (rate limit).",
    "failed_to_fetch_geolocation": "Location lookup failed.",
    "invalid_ip": "Location unknown: the IP address could not be resolved.",
    # scan overlay
    "scan_failed": "The scan could not be completed. It will be retried on the next scheduled run.",
    "unsafe_host": "This website address cannot be scanned.",
    # errors saved with a scan (status, certificate and links checks)
    "dns_failed": "The domain name could not be resolved.",
    "connection_failed": "Could not connect to the site.",
    "connection_error": "Could not connect to the site.",
    "timeout": "The site did not respond in time.",
    "client_error": "The request to the site failed.",
    "too_many_redirects": "The site redirects too many times.",
    "ssl_error": "The secure connection (SSL/TLS) could not be established.",
    "certificate_not_found": "No certificate was found.",
}

def get_user_message(error_code):
    return error_messages.get(error_code, "An unknown error has occurred. Please try again later.")


def get_scan_message(error):
    """Text for an error saved with a scan. Anything that is not a known code (e.g. a ready-made
    sentence such as "Unable to check links — ...", or a code from an older version) is shown as is."""
    return error_messages.get(error, error)