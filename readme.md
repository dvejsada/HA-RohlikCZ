# 🛒 Rohlík.cz Integration for Home Assistant

> [!CAUTION]
> **Signing in with email and password no longer works due to a change on Rohlík's side (December 2026).**
> The shops now require a browser security check (Cloudflare Turnstile) at login, which this integration cannot complete, so the login is blocked. Your credentials are not the problem. This is confirmed on Rohlík.cz and Knuspr.de; assume the other shops are affected too. An installation that is still logged in stops working at its next login, for example after a restart, reload or update.
>
> **Experimental alternative:** versions from 1.4.0-beta3 can use a [session from your browser](#browser-session-experimental) instead. Before you rely on it:
> - **It is not known yet how long a session lasts.** When it ends, the integration stops updating until you enter a new cookie.
> - Reading data was tested on Rohlík.cz only. Changing the cart, and the other shops, have not been tested with a browser session yet.
> - The cookie gives full access to your shop account. Never share it.
> - Older versions cannot use a browser session, so make a Home Assistant backup before updating.
>
> Follow [issue #125](https://github.com/dvejsada/HA-RohlikCZ/issues/125) for updates, and please report there how it works for you, without posting the cookie.

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub release](https://img.shields.io/github/v/release/dvejsada/HA-RohlikCZ)](https://github.com/dvejsada/HA-RohlikCZ/releases)
[![HA Version](https://img.shields.io/badge/Home%20Assistant-%3E%3D2025.2-blue)](https://www.home-assistant.io/)

Bring your **[Rohlík.cz](https://www.rohlik.cz)** grocery deliveries into Home Assistant! Track deliveries, monitor your cart, automate shopping, and never miss a delivery window — all from your smart home dashboard.

> **What is Rohlík.cz?**  
> Rohlík.cz is one of the most popular online grocery and food-delivery services in the Czech Republic (also operating as Knuspr.de in Germany, Gurkerl.at in Austria, Kifli.hu in Hungary and Sezamo.ro in Romania — all supported by this integration). They deliver fresh groceries, household goods and more — often within hours.

> [!WARNING]
> This integration uses a reverse-engineered API from the Rohlík.cz website. It is **not** officially supported by Rohlík.cz. Use it at your own risk.

---

## ✨ What Can You Do With This Integration?

- 📦 **Track your next delivery** — see exactly when your groceries arrive, right on your dashboard
- 🛒 **Monitor your shopping cart** — keep an eye on your cart total without opening the app
- ⏰ **Automate delivery reminders** — turn on porch lights or trigger a notification when a delivery window starts
- 🔍 **Add products to cart by voice** — use Home Assistant automations to add items hands-free
- 📅 **Calendar view** — all your delivery windows visible in the Home Assistant calendar
- 💳 **Account overview** — credit balance, premium status, reusable bag count, and more
- 🧩 **Ready-made dashboard cards** — install the companion [Rohlík.cz Cards](https://github.com/dvejsada/rohlik-cz-HA-cards) from HACS for a next-delivery card, a live shopping cart with search, delivery slots, account and spending cards

---

## 🚀 Installation

### Option 1 — HACS (Recommended)

Install in one click via the Home Assistant Community Store:

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=dvejsada&repository=HA-RohlikCZ&category=Integration)

> Don't have HACS yet? [Get it here](https://hacs.xyz/).

#### Trying pre-releases

New versions are sometimes published as pre-releases (betas) first. HACS hides them by default; to try one, open **Rohlík.cz** in HACS, click **⋮ → Redownload**, enable **Show beta versions** and pick the version. Please [report anything you run into](https://github.com/dvejsada/HA-RohlikCZ/issues).

### Option 2 — Manual Installation

1. Download `rohlikcz.zip` from the [latest release](https://github.com/dvejsada/HA-RohlikCZ/releases/latest).
2. Extract it into a new `config/custom_components/rohlikcz/` directory in your Home Assistant configuration.
3. Restart Home Assistant.

---

## ⚙️ Configuration

1. Go to **Settings → Devices & Services** in your Home Assistant UI.
2. Click **Add Integration** (the `+` button in the bottom right).
3. Search for **Rohlik.cz** and select it.
4. Choose how to sign in: **Email and password** (currently blocked by the shops), or [**Browser session (experimental)**](#browser-session-experimental).
5. With email and password, pick your **Shop** and enter its credentials:
   - **Shop** — Rohlík.cz, Knuspr.de, Gurkerl.at, Kifli.hu or Sezamo.ro
   - **Email** — your account email
   - **Password** — your account password
6. Click **Submit** — entities will be set up automatically.

Amounts (credit, cart total, spending) are reported in the shop's currency (CZK, EUR, HUF or RON).

> [!NOTE]
> If your password later changes or stops working, Home Assistant prompts you to sign in again (**re-authentication**) instead of the integration silently failing. Each account can only be added once.

> [!TIP]
> Entries created before shop selection existed point at Rohlík.cz. To move one to another shop (e.g. Knuspr.de), open the integration entry's **⋮ menu → Reconfigure** and pick the shop — no need to remove and re-add it. You can switch between a password and a browser session the same way; your entities and history are kept.

### Browser session (experimental)

Instead of your password, the integration can use a session you opened in a browser:

1. Log in to your shop in a **private** browser window.
2. Open the developer tools (F12) → **Application** (Chrome, Edge) or **Storage** (Firefox) → **Cookies**, and pick the shop's address.
3. Copy the value of the cookie whose name starts with `PHPSESSION`. Do this only **after** logging in.
4. Close the window **without logging out**; logging out ends the session.
5. Paste the value into the integration's **Session cookie** field.

> [!WARNING]
> The cookie gives full access to your shop account until the session ends. Never share it, for example in an issue. Home Assistant stores it like a password, and it is removed from the integration's diagnostics.

Good to know:

- **It is not known yet how long a session lasts.** When it ends, Home Assistant asks you for a new cookie.
- The integration never logs in or out with the cookie, so the session survives restarts and reloads.
- To end the session, log out in a browser that uses it. Removing the integration does not end it.
- Only reading data was tested, and only on Rohlík.cz. Changing the cart, and the other shops, have not been tested with a browser session yet.

> [!NOTE]
> The delivery sensors use the courier's **live delivery tracking** (status, estimated arrival and stops before your order) when the shop provides it. This was verified on Rohlík.cz; for other shops, or when tracking is not available, the **Delivery Time** sensor falls back to the shop's delivery announcement. Announcements that give a clock time work in every shop; "in N minutes" countdowns are currently only understood in Czech. Tracking uses an unofficial endpoint and is not kept across Home Assistant restarts (it is fetched again on the first refresh).

### Optional: Spending Analytics

After setup you can enable **Spending Analytics** at any time via the integration's **Configure** button:

- Choose which category levels to track (top-level, mid-level, detailed, most specific, per-item)
- Set how many top items to display in sensor attributes (default: 10)
- Optionally hide discontinued products from rankings

Enabling analytics triggers a one-time download of your full order history (this may take several minutes).

### Delivery time settings

The same **Configure** dialog also holds the delivery-time settings:

| Setting | Default | Description |
|---------|---------|-------------|
| **Last mile lead time** | 5 min | How long before the expected delivery time the **Delivery Last Mile** sensor turns on (1–30 minutes) |
| **Auto-refresh delivery time** | On | Refresh the courier's delivery time automatically from 30 minutes before the expected delivery until 10 minutes after it, and at least every minute while the courier is close (one stop away, on the way or at the door) until the order is delivered. Without auto-refresh, the delivery status is updated with the regular 10-minute refresh only |
| **Delivery time refresh interval** | 60 s | How often the automatic refresh runs (30–300 seconds); each refresh is a single lightweight request. While the courier is close it runs at least every 60 seconds |

---

## 📊 Entities

### 🔵 Binary Sensors

| Entity | Description |
|--------|-------------|
| **Premium Membership** | Active when your premium subscription is valid; premium details available as attributes |
| **Reusable Bags** | Active when reusable bags are enabled on your account |
| **Next Order** | Active when you have a scheduled upcoming order; order details as attributes: `order_data` (raw order) and `items` (name, quantity, price, textual amount and picture URL of every line) |
| **Timeslot Reservation** | Active when you have a reserved delivery timeslot |
| **Parents Club** | Active when you are a member of the Parents Club |
| **Express Available** | Active when express delivery is currently available in your area |
| **Delivery Last Mile** | Active from the configured lead time (default 5 minutes) before the courier's expected delivery time, or as soon as the courier arrives, until the order is delivered (at most an hour after the expected time). Only a courier estimate (tracking or announcement) turns it on, never the booked slot alone. Once the courier is on the way it stays on even if the estimate moves a few minutes later — handy as a condition for opening the building entrance when the doorbell rings |
| **Courier at the Door** | Active from the moment the courier arrives at your address until the order is delivered, from the shop's live delivery tracking. It stays on through a failed refresh or a restart, so it is a safe automation trigger — see [`automations/courier_arrived.yaml`](automations/courier_arrived.yaml). Needs **Auto-refresh delivery time** (on by default): the courier is usually at the door for only a few minutes, which the regular 10-minute refresh can miss |

### 🟢 Sensors

| Entity | Description |
|--------|-------------|
| **First Available Delivery** | Earliest available delivery time with location details |
| **Account ID** | Your Rohlík.cz account identifier |
| **Email** | Your registered email address |
| **Phone** | Your registered phone number |
| **Remaining Orders Without Limit** | Premium orders with no minimum price limit remaining |
| **Remaining Free Express Deliveries** | Free express deliveries still available |
| **Credit Balance** | Your current account credit (in the shop's currency) |
| **Reusable Bags** | Number of reusable bags on your account |
| **Premium Days Remaining** | Days left in your premium subscription *(premium users only)* |
| **Cart Total** | Current total value of your shopping cart; the `Minimum Order Price` attribute holds the shop's minimum order value (compare it with the total — `Can Order` also needs checkout details such as a delivery slot) |
| **Last Updated** | Timestamp of the last successful data refresh |
| **Slot Express Time** | Timestamp of the next available express delivery slot |
| **Slot Standard Time** | Timestamp of the nearest standard delivery slot |
| **Slot Eco Time** | Timestamp of the nearest eco delivery slot |
| **Delivery Slots** | Number of delivery windows of the coming days that still have free capacity; the `next_slots` attribute lists the next five of them with `id`, `date`, `day`, `since`, `till`, `minutes`, `free` (percent), `price`, `premium`, `eco`; `revision` changes whenever the full list changes. The full list (one-hour and, where offered, 15-minute windows) comes from `rohlikcz.get_delivery_slots`. No extra request: it reuses the slot data of the regular refresh. Not stored in the recorder. |
| **Favourites** | Number of your favourite products; the `products` attribute lists them with `id`, `name`, `amount`, `price`, `currency`, `in_stock`, `on_sale` and `image`. Disabled by default; enable it in the entity settings. Refreshed hourly while enabled. Not stored in the recorder. |
| **Delivery Slot Start** | Start of the delivery window for your next order |
| **Delivery Slot End** | End of the delivery window for your next order |
| **Delivery Time** | Predicted exact delivery time for your next order: the courier's tracked estimate when available (never before the slot start while the order is still queued, unless you allowed early delivery), otherwise the courier's announcement or the booked slot |
| **Delivery Status** | The courier's progress with your next order: `in_queue`, `on_the_way`, `arrived`, `handing_over` or `delivered` (shown for 30 minutes after delivery, or at least 5 minutes before the next order takes over); unknown when the shop provides no tracking |
| **Stops Before Delivery** | How many stops the courier makes before yours; `0` means you are next |
| **Courier Distance** | Straight-line distance from the courier to your address, while the courier is on the way or at the door (not the driving distance, which is longer). Unknown otherwise, or when the courier's position is outdated (see the note under **Courier on the Map**) |
| **Delivery Time Remaining** | Minutes until the **Delivery Time**, counted down locally every minute between refreshes (within 90 minutes of delivery). Shows 0 when the delivery is due and unknown an hour after it; the `source` attribute says whether the time comes from courier tracking, the courier's announcement or only the booked slot |
| **Monthly Spent** | Total amount spent this month |
| **Yearly Spent** | Total amount spent this year *(requires Spending Analytics)* |
| **All Time Spent** | Total spent across all tracked orders *(requires Spending Analytics)*; the `by_year` attribute breaks the total down per year (`total` and `order_count` per year) |

### 🗺️ Courier on the Map (opt-in)

| Entity | Description |
|--------|-------------|
| **Courier** | A `device_tracker` at the courier's live position while they are on the way or at your door, so it shows on the **Map** card and can trigger zone automations (e.g. "courier entered Home"). The state is unknown when there is no delivery under way or the position is outdated. The `position_recorded` attribute says when the shop recorded the position |

> [!NOTE]
> The **Courier** entity is **disabled by default**: it records a third party's location in your Home Assistant history. Enable it under **Settings → Devices & Services → Rohlík.cz → entities**, and consider excluding it from the [recorder](https://www.home-assistant.io/integrations/recorder/) if you don't need its history. The position moves only as often as the integration refreshes, about once a minute while the courier is close with **Auto-refresh delivery time** on, so it moves in steps rather than smoothly as in the shop's app. A position is shown for at most **5 minutes** after the shop recorded it (or after it was fetched), and never when the shop marks it as outdated; after that both entities are unknown until a newer position arrives (the age is measured with your Home Assistant clock, so keep it in sync). Without auto-refresh the regular 10-minute refresh is too slow, so the position is unknown most of the time. Zone states such as `home` come from your Home Assistant zones: `home` means "at your door" only if your delivery address is your Home Assistant home location. Courier position comes from the unofficial tracking endpoint and is **experimental**.

### 🔔 Shop Notifications (opt-in)

| Entity | Description |
|--------|-------------|
| **Shop Notification** | An `event` entity that fires once for each new message from the shop (the bell icon in the app), such as credits for returned packaging. The attributes hold its `id`, `title`, `text`, `link` and `date`. Messages you already have when you enable it are not reported |

> [!NOTE]
> The **Shop Notification** entity is **disabled by default**: it needs an extra request, and many messages are advertising. Enable it under **Settings → Devices & Services → Rohlík.cz → entities**. New messages are checked once an hour. The shop does not mark advertising. In the messages seen so far, those about the account link to your profile, so the example [`automations/shop_notification.yaml`](automations/shop_notification.yaml) forwards only these.

### 📅 Calendar

**Orders Calendar** — Shows all upcoming and recent delivery windows as calendar events (entity ID typically ending in `_orders_calendar`, for example `calendar.rohlikcz_orders_calendar`; your actual ID may vary).

| Field | Value |
|-------|-------|
| **Event Title** | Order number (e.g., `Order 123456789`) |
| **Event Start** | Delivery window start time |
| **Event End** | Delivery window end time |
| **Event Description** | Order status, item count, and total price |
| **State** | `on` during an active delivery window, `off` otherwise |

Events are sourced from upcoming orders and the last 50 delivered orders. Events disappear automatically once an order falls outside that window.

**Ideas for using the calendar:**
- View all deliveries in the Home Assistant calendar UI
- Trigger automations when a delivery window starts
- Query upcoming deliveries with the `calendar.get_events` service

---

### 💰 Spending Analytics Sensors (opt-in)

When analytics levels are enabled in the integration options, the following sensors are created (each with "this year" and "all time" variants):

- **Top Categories** (L0) - Spending by top-level categories (e.g. Drinks, Drugstore)
- **Categories** (L1) - Spending by mid-level categories (e.g. Hot drinks, Cleaning products)
- **Detailed Categories** (L2) - Spending by detailed categories (e.g. Coffee, Universal cleaner)
- **Specific Categories** (L3) - Spending by most specific categories (e.g. Bean coffee, Spray cleaner)
- **Per-Item** - Spending by individual product (e.g. Tchibo Barista, Savo Spray)

Each sensor's attributes contain the top N items (configurable, default 10) sorted by spending, with `total_count`, `spent`, `units`, and `avg_unit_price` per entry.

---

## 🔧 Actions (Service Calls)

| Action | Description |
|--------|-------------|
| **`rohlikcz.add_to_cart`** | Add a product to your cart by product ID and quantity |
| **`rohlikcz.search_product`** | Search for products available on Rohlík.cz by name; every result includes an `image` URL when the shop sends one |
| **`rohlikcz.search_and_add_to_cart`** | Search for a product by name and add it to your cart in one step |
| **`rohlikcz.get_shopping_list`** | Retrieve products from a saved Rohlík.cz shopping list by its ID |
| **`rohlikcz.get_cart_content`** | Get the current contents of your shopping cart, with an `image` URL per product when available |
| **`rohlikcz.get_product`** | Name, price, stock and picture of one product by its ID |
| **`rohlikcz.get_favourites`** | Fetch your favourite products now (also refreshes the **Favourites** sensor if it is enabled) |
| **`rohlikcz.get_delivery_slots`** | Every delivery window from the last refresh; `only_available: true` leaves out booked-out windows |
| **`rohlikcz.declare_returned_bags`** | Tell Rohlík how many reusable bags you will hand to the courier with your next order (or the one in `order_id`); returns the shop's confirmation |
| **`rohlikcz.update_data`** | Force an immediate full data refresh from Rohlík.cz |
| **`rohlikcz.refresh_slots`** | Cheaply refresh only the delivery-slot data with a single request — light enough to poll every few seconds to catch express availability |
| **`rohlikcz.update_delivery_times`** | Cheaply refresh only the delivery tracking (and the delivery-time announcement when tracking has no estimate) — light enough to poll every minute to track the shifting delivery ETA |
| **`rohlikcz.fetch_order_history`** | Download your complete order history and store it locally (backfill) |
| **`rohlikcz.enrich_orders`** | Enrich stored orders with item details and product categories to populate the spending sensors |

> [!NOTE]
> `add_to_cart` and `search_and_add_to_cart` **fail with an error** when Rohlík does not confirm the add (earlier versions returned an empty `added_products` list or `"success": true` instead). `search_and_add_to_cart` also fails when the search request itself fails, and still returns `"success": false` when no product matches. To handle a failure in an automation, set `continue_on_error: true` on the action and check its response, as [`automations/add_to_cart.yaml`](automations/add_to_cart.yaml) does.

> [!TIP]
> Want a notification the moment express delivery opens up? See [`automations/refresh_slots.yaml`](automations/refresh_slots.yaml) for an example that polls `refresh_slots` every 15 seconds while armed and notifies you when the **Express Available** sensor turns on.

> [!TIP]
> Want your phone to ask how many bags you are returning? See [`automations/declare_returned_bags.yaml`](automations/declare_returned_bags.yaml): it asks after each order and sends your reply to Rohlík with `declare_returned_bags`. The integration never reports bags by itself. For shops other than Rohlík.cz, the action needs a `bag_type_id`, because their bag IDs are not known yet ([tell us](https://github.com/dvejsada/HA-RohlikCZ/issues) if you find yours).

> [!TIP]
> The delivery ETA shifts a lot right before the courier arrives. With **Auto-refresh delivery time** on (the default), the integration keeps the delivery-time sensors up to date by itself. If you turn it off, [`automations/update_delivery_times.yaml`](automations/update_delivery_times.yaml) is an example that polls `update_delivery_times` yourself instead.

---

## 🔄 Data Updates

Data is refreshed from Rohlík.cz **every 10 minutes** automatically. The update covers account details, premium status, delivery slots, shopping cart, and order history. Favourites and shop notifications are refreshed once an hour while the **Favourites** sensor or the **Shop Notification** entity is enabled.

**Upgrade note:** the shopping cart to-do list now uses its translated name ("… Shopping Cart", "… Warenkorb"); the entity ID does not change.

You can trigger an immediate refresh at any time using the **`rohlikcz.update_data`** action, refresh just the delivery slots more frequently with **`rohlikcz.refresh_slots`**, or refresh just the delivery tracking and announcement with **`rohlikcz.update_delivery_times`**.

Changing the cart (the cart actions or the **Shopping Cart** to-do list) re-reads only the cart, so the cart entities are current when the action finishes; everything else updates at the next regular refresh.

---

## 🩺 Diagnostics

If something isn't working, download the integration's diagnostics from **Settings → Devices & Services → Rohlík.cz → ⋮ (three dots) → Download diagnostics** and attach the file to your bug report. Credentials and personal details (email, phone, name, address) are automatically redacted.

---

## 🔗 Related Projects

### 🧩 Dashboard cards

**[Rohlík.cz Cards](https://github.com/dvejsada/rohlik-cz-HA-cards)** is a set of custom Lovelace cards built for this integration: **Next Delivery** (countdown, live ETA and courier announcement, plus a badge), **Shopping Cart** (your cart with quantity steppers, product search and an Order button), **Delivery Slots** (express/standard/eco with capacity and an express watch mode), **Account** and **Spending** (month, year, all-time and category breakdown). Every card only needs you to pick your Rohlík.cz device in the visual editor, speaks Czech and English, and follows your dashboard theme.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=dvejsada&repository=rohlik-cz-HA-cards&category=dashboard)

![Rohlík.cz cards overview](https://raw.githubusercontent.com/dvejsada/rohlik-cz-HA-cards/main/docs/images/overview.png?v=0.1.0-alpha)

### 🤖 AI assistant

Want to do your Rohlík.cz shopping by **just talking to your AI assistant**? Check out the companion **[Rohlík MCP Server](https://github.com/dvejsada/rohlik-mcp)** — a [Model Context Protocol](https://modelcontextprotocol.io) server that connects Rohlík.cz to AI assistants like Claude. Search products, manage your cart, find recipes, and track orders entirely through conversation. Runs as a Docker container and works alongside this integration.

---

## 🤝 Contributing & Support

- 🐛 Found a bug? [Open an issue](https://github.com/dvejsada/HA-RohlikCZ/issues)
- 💬 Have a question or idea? Use the [Discussions](https://github.com/dvejsada/HA-RohlikCZ/discussions) tab
- ⭐ If you find this integration useful, consider giving the repository a star!

> **Disclaimer:** This integration is an independent community project and is not affiliated with, endorsed by, or supported by Rohlík.cz. Changes to the Rohlík.cz platform may affect functionality.
