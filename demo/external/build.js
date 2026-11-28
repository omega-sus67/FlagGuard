export const version = "2.0.0";

export function readDeliveryFee(config) {
  return config.delivery?.fee_cents ?? config.delivery_fee_cents;
}
