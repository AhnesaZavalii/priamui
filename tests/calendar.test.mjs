import assert from "node:assert/strict";
import test from "node:test";
import {
    calendarMonth, durationText, endDateLimit, moveMonth, travelDays,
} from "../static/js/trip-calendar.js";

const utc = (date) => Date.parse(`${date}T00:00:00Z`);
const iso = (time) => new Date(time).toISOString().slice(0, 10);

test("одноденна подорож і українські закінчення", () => {
    assert.equal(travelDays("2028-05-01", "2028-05-01"), 1);
    assert.equal(durationText(1), "1 день, 0 ночей");
    assert.equal(durationText(2), "2 дні, 1 ніч");
    assert.equal(durationText(6), "6 днів, 5 ночей");
    assert.equal(durationText(12), "12 днів, 11 ночей");
    assert.equal(durationText(22), "22 дні, 21 ніч");
});

test("дні рахуються включно через межу місяця, року та високосний день", () => {
    assert.equal(travelDays("2027-12-31", "2028-01-02"), 3);
    assert.equal(travelDays("2028-02-28", "2028-03-01"), 3);
    assert.equal(travelDays("2027-02-28", "2027-03-01"), 2);
    assert.equal(travelDays("2028-02-28", "2028-02-27"), 0);
});

test("завершення обмежене 30 днями включно", () => {
    assert.equal(endDateLimit("2028-01-31", 30), "2028-02-29");
    assert.equal(endDateLimit("2027-12-20", 30), "2028-01-18");
    assert.equal(endDateLimit("9999-12-30", 30), "9999-12-31");
    assert.equal(travelDays("2028-01-31", endDateLimit("2028-01-31", 30)), 30);
});

test("навігація затискає день до кінця місяця і враховує високосний рік", () => {
    assert.equal(iso(moveMonth(utc("2028-01-31"), 1)), "2028-02-29");
    assert.equal(iso(moveMonth(utc("2028-02-29"), 12)), "2029-02-28");
    assert.equal(iso(moveMonth(utc("2028-01-31"), -1)), "2027-12-31");
});

test("сітка починається у понеділок і показує 29 лютого", () => {
    const days = calendarMonth(utc("2028-02-20"));
    assert.equal(days.length, 42);
    assert.equal(days[0], null);
    assert.equal(iso(days[1]), "2028-02-01");
    assert.equal(iso(days[29]), "2028-02-29");
    assert.equal(days[30], null);
});
