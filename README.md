# Kalanology — Multi-Supplier E-Commerce Platform

A Persian, RTL, mobile-first e-commerce platform built with Django and PostgreSQL.

Kalanology is designed around a multi-supplier architecture, providing product management, customer accounts, shopping cart functionality, order processing, and online payment integration.

**Website:** https://kalanology.ir

## Technology Stack

- **Backend:** Python 3.12, Django 5.2.7
- **Database:** PostgreSQL
- **Frontend:** HTML, CSS, JavaScript
- **UI Framework:** Bootstrap 5.3 (RTL)
- **Typography:** Vazirmatn
- **Configuration:** django-environ
- **Payment Integration:** ZarinPal
- **Version Control:** Git and GitHub

## Features

### User Accounts
- Custom Django user model.
- Phone-number-based user identification.
- Account and authentication functionality.

### Product Management
- Product catalog and product detail pages.
- Product and supplier data management.
- Separation of customer-facing product information from supplier-specific data.

### Multi-Supplier Architecture
- Supplier management.
- Supplier-specific product records.
- Support for multiple supplier records associated with products.
- Centralized supplier product selection logic.

### Shopping Cart and Orders
- Shopping cart functionality.
- Order creation and management.
- Customer order ownership and access control.

### Payment Processing
- ZarinPal payment integration.
- Payment attempt tracking.
- Payment verification and status handling.
- Handling of ambiguous payment outcomes and review-required states.

### Application Configuration
- Separate development and production settings.
- Environment-based configuration.
- PostgreSQL database configuration.
- Production-oriented security settings.
- Persian language and right-to-left layout support.

## Supplier Integration

The project includes a supplier integration module.

The Shopisho integration currently includes:

- HTML data parsing.
- Data normalization.
- Input validation.
- Local fixture-based testing.
- Dry-run processing.

**Important:** Automated live synchronization with Shopisho is not currently implemented. The existing integration code should not be considered a production-ready live synchronization service.

## Project Structure

```text
.
├── apps/
│   ├── accounts/
│   ├── cart/
│   ├── catalog/
│   ├── core/
│   ├── integrations/
│   ├── orders/
│   └── suppliers/
├── config/
│   └── settings/
│       ├── base.py
│       ├── development.py
│       └── production.py
├── templates/
├── static/
├── manage.py
├── README.md
└── .env.example
```

## Local Development Setup

### Prerequisites

- Python 3.12
- PostgreSQL
- Git

### 1. Clone the repository

```bash
git clone https://github.com/sanginabadim/kalanology.git
cd kalanology
```

### 2. Create and activate a virtual environment

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Linux and macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

Install the Python dependencies using:

```bash
pip install -r requirements.txt
```
### 4. Configure environment variables

Create a `.env` file based on `.env.example` and provide the appropriate local configuration.

The application uses environment variables for sensitive settings, including:

- `DJANGO_SECRET_KEY`
- `DJANGO_DEBUG`
- `DJANGO_ALLOWED_HOSTS`
- Database connection settings
- Payment gateway credentials
- SMS provider credentials

Use real credentials only in your local environment. Never commit your `.env` file or expose production credentials.

### 5. Configure PostgreSQL

Create a PostgreSQL database and configure the database connection using the environment variables expected by the project.

### 6. Apply database migrations

```bash
python manage.py migrate
```

### 7. Run the development server

```bash
python manage.py runserver
```

The application will be available at:

```text
http://127.0.0.1:8000/
```

## Django Settings

The project separates settings into different environments:

- `config.settings.base` — shared application configuration.
- `config.settings.development` — local development configuration.
- `config.settings.production` — production configuration.

Select the appropriate settings module through `DJANGO_SETTINGS_MODULE` when running management commands.

## Testing

The project includes Django tests for application functionality, including account, order, and payment-related behavior.

Run the test suite with:

```bash
python manage.py test
```

## Security Considerations

- Sensitive configuration is loaded through environment variables.
- Production settings disable Django debug mode.
- Production security settings include HTTPS-related protections.
- Payment processing includes safeguards for uncertain transaction outcomes.
- Local mock integrations are separated from production behavior.

This README does not constitute a security audit or a guarantee that every deployment configuration is secure.

## Project Status

Kalanology is an actively developed e-commerce project.

Implemented areas include the core Django application, supplier data management, shopping cart and order functionality, and payment integration.

Supplier live synchronization and further platform improvements remain ongoing development areas.

## Author

**Mohammad Ali Sanginabadi**

Python and Django Developer

GitHub: [@sanginabadim](https://github.com/sanginabadim)

Website: [kalanology.ir](https://kalanology.ir)
