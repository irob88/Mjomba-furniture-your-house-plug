# Mjomba Furniture

A furniture marketplace for Nairobi, built with Django. Mjomba sells its own furniture, approved outside sellers list theirs, and customers order on WhatsApp.

## Run it on your computer

    cd ~/mjomba-furniture
    source venv/bin/activate
    python manage.py runserver

Open http://127.0.0.1:8000/. Your dashboard is at http://127.0.0.1:8000/dashboard/.

Setting up on a new computer: create a virtual environment, run `pip install -r requirements.txt`, copy `.env.example` to `.env` and set `SECRET_KEY`, then run `python manage.py migrate`, `createcachetable`, `setup_shop` and `createsuperuser`.

## How it works

| Step | Rule |
|---|---|
| Order | An order is an enquiry. It holds no stock until staff confirm it. |
| Confirm | Holds the stock for 48 hours, then gives it back automatically. |
| Payment | Customers pay after delivery. Customised items need a deposit first (40%, editable in Settings). Staff record both on the order's page. Customers are never sent M-Pesa prompts. |
| Record sale | Takes the stock, works out the commission and creates any referral reward. |
| Outside sellers | Approved once. Every new or edited listing is approved too. |
| Listing fee | First listing free for 24 hours, then 5 days for KSh 60 (item up to 1,500), 100 (to 5,000), 130 (to 10,000) or 199 (above). Same rate per day for 10 or 30 days. |
| Commission | 10% below KSh 4,000, 15% from KSh 4,000, based on the price of one item. |
| Referral reward | Mjomba-owned items only, on a new customer's first completed order. |

Fees, rates and times are in Dashboard > Settings. Give staff access in /admin/ by ticking "Staff status" and adding one of the groups: Shop staff, Shop managers or Finance.

## Marketing (`marketing/`, at /dashboard/marketing/)

| Step | Rule |
|---|---|
| Who | Give someone the Marketing role in Dashboard > Team. They prepare posts. Only the shop owner approves them. |
| Facts | Posts use the shop's own products and prices. Outside sellers' items are never advertised. |
| Checks | A wrong price, a missing fact, or an unconfirmed promise (free delivery, deposits) stops a post. |
| Approval | Covers exactly what the owner saw. A new text, photo, price, date or stock status cancels it. |
| Posting | By hand, with steps for each channel. Facebook and Instagram can post by themselves after the owner approves, once connected and switched on in Marketing > Settings. |
| Failures | Shown with the reason. Nothing is ever retried by itself, so a post cannot go out twice. A post missed by more than 6 hours waits for a person. |
| Google Sheets | By file: download the sheet in Product facts, fill it in, save as CSV, upload, tick what to keep. Only the owner can change prices. |

### Connecting Facebook and Instagram

1. Instagram must be a professional account linked to the Facebook Page.
2. At developers.facebook.com create an app with the Page and Instagram permissions: `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish`. Publish the app (Live), or only people with a role on it can see its posts.
3. In Render set `META_PAGE_ID`, `META_PAGE_TOKEN` (a long-lived Page token) and `META_APP_SECRET`. `META_INSTAGRAM_ID` is only needed if the Page does not report it. `META_VERSION` defaults to v27.0.
4. In Marketing > Settings press Test the connection, then tick the channels that may post by themselves.
5. For posts with a date, set `MARKETING_RUN_KEY` to a long random word. A timer then sends `POST /dashboard/marketing/run/` every 10 minutes with the header `X-Run-Key`.

Never put these values in the code or in GitHub. Everything is in the same database, so `backup_data` includes it.

## Test

    python manage.py test

One test needs PostgreSQL (two people buying the last item). It is skipped on SQLite. Set `DATABASE_URL` to include it.

## Put it on Render

1. Back up the live database first (`pg_dump`, or Render's own backups).
2. Build command: `./build.sh`. Start command: `gunicorn config.wsgi:application --timeout 120` (the timeout leaves room for video uploads). Health check path: `/healthz`.
3. Environment variables: `SECRET_KEY`, `DATABASE_URL`, `CLOUDINARY_URL`, and `DEBUG=False`. With your own domain, also set `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` (`https://yourdomain`).
4. Password reset emails need the `EMAIL_...` values in `.env.example`.

Render deletes uploaded files on every deploy, so do not skip `CLOUDINARY_URL`. Photos uploaded before Cloudinary was connected must be uploaded again.

## Automatic M-Pesa for sellers' listing fees

Off until every `MPESA_...` value is set. Until then sellers type their M-Pesa code and Finance checks it in Dashboard > Listing fees. A Till or Paybill is required. Safaricom cannot send prompts for a personal number. With a Till, set `MPESA_TRANSACTION_TYPE=CustomerBuyGoodsOnline`, `MPESA_SHORTCODE` to the store number and `MPESA_PARTY_B` to the till number. The automatic path has been tested only against a simulated M-Pesa, so try it in Safaricom's sandbox before going live.

## Backups

`python manage.py backup_data FOLDER` saves every record. The file contains customers' details, so keep it private. Photos live in Cloudinary (or `media/`) and are not included. Schedule database backups on Render as well.
