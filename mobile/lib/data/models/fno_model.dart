class OptionGreekModel {
  final double? delta;
  final double? gamma;
  final double? theta;
  final double? vega;
  final double? rho;

  const OptionGreekModel({
    this.delta,
    this.gamma,
    this.theta,
    this.vega,
    this.rho,
  });
}

class OptionChainStrikeModel {
  final double strike;
  final double? callPrice;
  final double? callOi;
  final double? callOiChange;
  final double? callIv;
  final OptionGreekModel callGreeks;
  final double? putPrice;
  final double? putOi;
  final double? putOiChange;
  final double? putIv;
  final OptionGreekModel putGreeks;
  final String? buildupType;

  const OptionChainStrikeModel({
    required this.strike,
    this.callPrice,
    this.callOi,
    this.callOiChange,
    this.callIv,
    this.callGreeks = const OptionGreekModel(),
    this.putPrice,
    this.putOi,
    this.putOiChange,
    this.putIv,
    this.putGreeks = const OptionGreekModel(),
    this.buildupType,
  });
}

class FnoOverviewModel {
  final String symbol;
  final double? spotPrice;
  final double? pcr;
  final double? maxPain;
  final double? ivRank;
  final double? ivPercentile;
  final String? expiryDate;
  final double? marginRequired;
  final List<OptionChainStrikeModel> optionChain;
  final bool isVerifiedLive;
  final bool isSynthetic;
  final bool isStale;
  final String? provider;
  final String? timestamp;
  final String? statusMessage;
  final String? errorMessage;

  const FnoOverviewModel({
    required this.symbol,
    this.spotPrice,
    this.pcr,
    this.maxPain,
    this.ivRank,
    this.ivPercentile,
    this.expiryDate,
    this.marginRequired,
    this.optionChain = const [],
    this.isVerifiedLive = false,
    this.isSynthetic = false,
    this.isStale = false,
    this.provider,
    this.timestamp,
    this.statusMessage,
    this.errorMessage,
  });
}

class FnoPositionModel {
  final String symbol;
  final int quantity;
  final double? avgPrice;
  final double? ltp;
  final double? pnl;
  final bool isPaper;

  const FnoPositionModel({
    required this.symbol,
    required this.quantity,
    this.avgPrice,
    this.ltp,
    this.pnl,
    required this.isPaper,
  });
}
