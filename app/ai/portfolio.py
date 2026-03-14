"""
AI Portfolio Analysis Module
Analyzes holdings for concentration risk, sector exposure, diversification
Designed to plug in ML models or LLMs later
"""
from app import db
from app.models import PortfolioSnapshot
from datetime import datetime, date
from typing import Dict, List, Any
import logging

logger = logging.getLogger(__name__)

# Sector mapping (simplified - expand with full NSE sector data)
SECTOR_MAP = {
    'RELIANCE': 'Energy', 'ONGC': 'Energy', 'IOC': 'Energy',
    'INFY': 'Technology', 'TCS': 'Technology', 'WIPRO': 'Technology', 'HCL': 'Technology',
    'HDFCBANK': 'Banking', 'ICICIBANK': 'Banking', 'SBIN': 'Banking', 'AXISBANK': 'Banking',
    'HINDUNILVR': 'FMCG', 'ITC': 'FMCG', 'NESTLEIND': 'FMCG',
    'SUNPHARMA': 'Pharma', 'DRREDDY': 'Pharma', 'CIPLA': 'Pharma',
    'TATASTEEL': 'Metals', 'JSWSTEEL': 'Metals', 'HINDALCO': 'Metals',
    'MARUTI': 'Auto', 'TATAMOTORS': 'Auto', 'BAJAJ-AUTO': 'Auto',
}


def analyze_portfolio(user, broker_account) -> Dict[str, Any]:
    """
    Full portfolio analysis pipeline.
    Returns analysis dict and saves snapshot to DB.
    """
    from app.brokers.factory import get_broker

    try:
        broker = get_broker(broker_account)
        holdings = broker.get_holdings()

        if not holdings:
            return {'error': 'No holdings found'}

        analysis = {
            'total_holdings': len(holdings),
            'total_invested': sum(h.average_price * h.quantity for h in holdings),
            'current_value': sum(h.current_value for h in holdings),
            'total_pnl': sum(h.pnl for h in holdings),
            'sector_exposure': _analyze_sectors(holdings),
            'concentration_risk': _check_concentration(holdings),
            'diversification_score': _diversification_score(holdings),
            'recommendations': _generate_suggestions(holdings),
            'analyzed_at': datetime.utcnow().isoformat()
        }

        analysis['pnl_pct'] = (
            (analysis['total_pnl'] / analysis['total_invested'] * 100)
            if analysis['total_invested'] > 0 else 0
        )

        # Save snapshot
        snapshot = PortfolioSnapshot(
            user_id=user.id,
            snapshot_date=date.today(),
            total_value=analysis['current_value'],
            invested_value=analysis['total_invested'],
            pnl=analysis['total_pnl'],
            pnl_pct=analysis['pnl_pct'],
            holdings_json=[{
                'symbol': h.symbol,
                'quantity': h.quantity,
                'avg_price': h.average_price,
                'current_value': h.current_value,
                'pnl': h.pnl
            } for h in holdings],
            analysis_json=analysis
        )

        # Upsert
        existing = PortfolioSnapshot.query.filter_by(
            user_id=user.id, snapshot_date=date.today()
        ).first()
        if existing:
            db.session.delete(existing)
        db.session.add(snapshot)
        db.session.commit()

        logger.info(f"Portfolio analysis complete for user {user.id}")
        return analysis

    except Exception as e:
        logger.exception(f"Portfolio analysis error for user {user.id}: {e}")
        return {'error': str(e)}


def _analyze_sectors(holdings) -> Dict[str, float]:
    """Calculate sector allocation percentages."""
    total_value = sum(h.current_value for h in holdings)
    if total_value == 0:
        return {}

    sector_values = {}
    for h in holdings:
        sector = SECTOR_MAP.get(h.symbol.upper(), 'Other')
        sector_values[sector] = sector_values.get(sector, 0) + h.current_value

    return {
        sector: round(value / total_value * 100, 2)
        for sector, value in sector_values.items()
    }


def _check_concentration(holdings) -> List[Dict]:
    """Flag stocks with > 20% portfolio weight."""
    total_value = sum(h.current_value for h in holdings)
    if total_value == 0:
        return []

    risks = []
    for h in holdings:
        pct = h.current_value / total_value * 100
        if pct > 20:
            risks.append({
                'symbol': h.symbol,
                'allocation_pct': round(pct, 2),
                'risk_level': 'HIGH' if pct > 30 else 'MEDIUM',
                'message': f"{h.symbol} is {pct:.1f}% of your portfolio — consider reducing"
            })
    return risks


def _diversification_score(holdings) -> int:
    """Score from 0-100 based on sector diversification and position sizing."""
    if not holdings:
        return 0

    num_holdings = len(holdings)
    num_sectors = len(set(SECTOR_MAP.get(h.symbol.upper(), 'Other') for h in holdings))

    total_value = sum(h.current_value for h in holdings)
    max_pct = max(h.current_value / total_value * 100 for h in holdings) if total_value > 0 else 100

    score = min(100, (
        (min(num_holdings, 15) / 15 * 40) +     # up to 40 pts for 15+ stocks
        (min(num_sectors, 8) / 8 * 40) +         # up to 40 pts for 8+ sectors
        (max(0, (100 - max_pct)) / 100 * 20)     # up to 20 pts for low concentration
    ))

    return int(score)


def _generate_suggestions(holdings) -> List[str]:
    """Generate simple AI-style portfolio suggestions."""
    suggestions = []

    sectors = _analyze_sectors(holdings)
    num_sectors = len(sectors)

    if num_sectors < 3:
        suggestions.append("⚠️ Your portfolio is concentrated in few sectors. Consider diversifying into Banking, IT, or FMCG.")

    if len(holdings) < 5:
        suggestions.append("📊 You have fewer than 5 stocks. A broader portfolio reduces individual stock risk.")

    for symbol, sector in SECTOR_MAP.items():
        if sector == 'Technology' and not any(h.symbol.upper() == symbol for h in holdings):
            if 'Technology' not in sectors:
                suggestions.append("💡 Consider adding exposure to Technology sector stocks like INFY or TCS.")
                break

    concentration_risks = _check_concentration(holdings)
    for risk in concentration_risks:
        suggestions.append(f"🔴 {risk['message']}")

    if not suggestions:
        suggestions.append("✅ Your portfolio looks well-diversified! Keep monitoring your TSL levels.")

    return suggestions
