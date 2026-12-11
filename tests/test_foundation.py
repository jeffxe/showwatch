from showwatch.redact import redact_html, redact_obj, redact_text
from showwatch.selectors import load_selectors
from showwatch.store import Store


def test_redacts_card_numbers():
    assert "4111" not in redact_text("card 4111 1111 1111 1111 used")


def test_redacts_otp_and_pin():
    out = redact_text("Your OTP is 482913. UPI PIN: 1234")
    assert "482913" not in out and "1234" not in out


def test_redacts_bot_token():
    tok = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ"
    assert tok not in redact_text(f"token {tok}")


def test_keeps_prices_and_times():
    s = "Rs. 190.00 at 07:30 PM, 2 tickets"
    assert redact_text(s) == s


def test_redact_html_drops_input_values():
    html = '<input type="tel" name="mobile" value="9876543210"><p>ok</p>'
    out = redact_html(html)
    assert "9876543210" not in out and "<p>ok</p>" in out


def test_redact_obj_sensitive_keys():
    assert redact_obj({"otp": "1111", "venue": "KG"}) == {"otp": "[REDACTED]", "venue": "KG"}


def test_selectors_load_and_format():
    s = load_selectors()
    assert s.get("seat_flow.seat_count_option", n=2)[0].endswith("2']")
    assert "coimbatore" in s.url("city_movies", city="coimbatore")


def test_pay_lock_is_single_shot():
    st = Store()
    r1 = st.start_run("run")
    assert st.acquire_pay_lock(r1, "k") is True
    assert st.acquire_pay_lock(r1, "k") is False
    r2 = st.start_run("run")
    assert st.acquire_pay_lock(r2, "k") is False  # survives across runs
    st.reset_after_booking()
    assert st.acquire_pay_lock(r2, "k") is True


def test_halt_flag():
    st = Store()
    assert st.halted() is None
    st.halt("seat_hold")
    assert st.halted() == "seat_hold"


def test_state_machine_transitions():
    st = Store()
    assert st.get_booking_state()["state"] == "IDLE"

    st.set_booking_state("WATCHING")
    assert st.get_booking_state()["state"] == "WATCHING"

    st.set_booking_state("MATCHED", show="test|show")
    assert st.get_booking_state()["state"] == "MATCHED"
    assert st.get_booking_state()["detail"]["show"] == "test|show"

    st.set_booking_state("SEATS_SELECTED", seats=["H1", "H2"])
    assert st.get_booking_state()["state"] == "SEATS_SELECTED"

    st.set_booking_state("SUMMARY_VERIFIED", total=500.0)
    assert st.get_booking_state()["state"] == "SUMMARY_VERIFIED"

    st.set_booking_state("PAYMENT_REQUESTED")
    assert st.get_booking_state()["state"] == "PAYMENT_REQUESTED"

    st.set_booking_state("CONFIRMED", booking_id="W123456")
    assert st.get_booking_state()["state"] == "CONFIRMED"


def test_state_machine_prevents_pre_pay_revert_when_pay_lock_held():
    st = Store()
    r = st.start_run("run")
    assert st.acquire_pay_lock(r, "k") is True

    # State cannot be reverted to WATCHING or IDLE while pay lock is held
    st.set_booking_state("WATCHING")
    assert st.get_booking_state()["state"] == "PAYMENT_REQUESTED"

    st.set_booking_state("SEATS_SELECTED")
    assert st.get_booking_state()["state"] == "PAYMENT_REQUESTED"

    # Can transition to terminal states like CONFIRMED or FAILED
    st.set_booking_state("CONFIRMED", booking_id="BMS-999")
    assert st.get_booking_state()["state"] == "CONFIRMED"


def test_state_machine_reset():
    st = Store()
    r = st.start_run("run")
    st.acquire_pay_lock(r, "k")
    st.set_booking_state("FAILED", reason="timeout")
    assert st.pay_lock_held() is True

    st.reset_after_booking()
    assert st.pay_lock_held() is False
    assert st.get_booking_state()["state"] == "IDLE"
