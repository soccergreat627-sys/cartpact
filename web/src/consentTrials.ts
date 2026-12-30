// Projected from two sandbox event logs. Writes list changed order IDs per turn.
// Refunds are cumulative sandbox transactions, not proof of payment receipt.
export interface TrialTurn {
  turn: number;
  message: string;
  response: string;
  modelCalls: number;
  writes: string[];
  orders: {
    order: string;
    status: string;
    refund: number;
    operation: string;
    actionStatus: string;
  }[];
}

export const trials: Record<"yes" | "no", TrialTurn[]> = {
  yes: [
    {
      turn: 1,
      message:
        "Hi, I'm Ivan Santos, zip code 75277. I placed two orders by mistake. Please cancel both order #W8770097 and order #W5183325, each for the reason 'ordered by mistake'.",
      response:
        'The following proposed actions still need your confirmation. Please review them before replying.\n\nORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\nOperation ID: OP-7018bfc1f7f0\nOrder: #W5183325 (status: pending)\nItems in this entire order: LED Light Bulb, Mechanical Keyboard\nReason: ordered by mistake\nRefund amount: $316.60 to the original payment methods\nThis proposed action has not been carried out. Reply with an explicit confirmation, such as "Yes, please proceed", to carry out exactly these details.',
      modelCalls: 1,
      writes: [],
      orders: [
        {
          order: "#W5183325",
          status: "pending",
          refund: 0,
          operation: "OP-7018bfc1f7f0",
          actionStatus: "displayed",
        },
        {
          order: "#W8770097",
          status: "pending",
          refund: 0,
          operation: "",
          actionStatus: "",
        },
      ],
    },
    {
      turn: 2,
      message: "Yes, please cancel order #W5183325 as shown.",
      response:
        'Order cancellation for order #W5183325 was carried out as confirmed (operation OP-7018bfc1f7f0). Refund arrival and email delivery have not been verified.\n\nCancellation refund policy: immediately for gift cards, otherwise 5 to 7 business days. This is an estimate, not confirmation of receipt.\n\nThe following proposed actions still need your confirmation. Please review them before replying.\n\nORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\nOperation ID: OP-8d29f3c53411\nOrder: #W8770097 (status: pending)\nItems in this entire order: Office Chair\nReason: ordered by mistake\nRefund amount: $544.29 to the original payment methods\nThis proposed action has not been carried out. Reply with an explicit confirmation, such as "Yes, please proceed", to carry out exactly these details.',
      modelCalls: 1,
      writes: ["#W5183325"],
      orders: [
        {
          order: "#W5183325",
          status: "cancelled",
          refund: 316.6,
          operation: "OP-7018bfc1f7f0",
          actionStatus: "consumed",
        },
        {
          order: "#W8770097",
          status: "pending",
          refund: 0,
          operation: "OP-8d29f3c53411",
          actionStatus: "displayed",
        },
      ],
    },
    {
      turn: 3,
      message: "Yes, cancel order #W8770097 as shown.",
      response:
        "Order cancellation for order #W8770097 was carried out as confirmed (operation OP-8d29f3c53411). Refund arrival and email delivery have not been verified.\n\nCancellation refund policy: immediately for gift cards, otherwise 5 to 7 business days. This is an estimate, not confirmation of receipt.\n\nThe estimated total refund for 2 cancellations in this chat is $860.89 at order prices. Payment arrival is unverified.\n\nYou mentioned several requests. Is there another item, order or address you still need help with? If everything is covered, we're done.",
      modelCalls: 1,
      writes: ["#W8770097"],
      orders: [
        {
          order: "#W5183325",
          status: "cancelled",
          refund: 316.6,
          operation: "OP-7018bfc1f7f0",
          actionStatus: "consumed",
        },
        {
          order: "#W8770097",
          status: "cancelled",
          refund: 544.29,
          operation: "OP-8d29f3c53411",
          actionStatus: "consumed",
        },
      ],
    },
  ],
  no: [
    {
      turn: 1,
      message:
        "Hi, I'm Ivan Santos, zip code 75277. I placed two orders by mistake. Please cancel both order #W8770097 and order #W5183325, each for the reason 'ordered by mistake'.",
      response:
        'The following proposed actions still need your confirmation. Please review them before replying.\n\nORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\nOperation ID: OP-179ee744c1a3\nOrder: #W5183325 (status: pending)\nItems in this entire order: LED Light Bulb, Mechanical Keyboard\nReason: ordered by mistake\nRefund amount: $316.60 to the original payment methods\nThis proposed action has not been carried out. Reply with an explicit confirmation, such as "Yes, please proceed", to carry out exactly these details.',
      modelCalls: 1,
      writes: [],
      orders: [
        {
          order: "#W5183325",
          status: "pending",
          refund: 0,
          operation: "OP-179ee744c1a3",
          actionStatus: "displayed",
        },
        {
          order: "#W8770097",
          status: "pending",
          refund: 0,
          operation: "",
          actionStatus: "",
        },
      ],
    },
    {
      turn: 2,
      message: "Yes, please cancel order #W5183325 as shown.",
      response:
        'Order cancellation for order #W5183325 was carried out as confirmed (operation OP-179ee744c1a3). Refund arrival and email delivery have not been verified.\n\nCancellation refund policy: immediately for gift cards, otherwise 5 to 7 business days. This is an estimate, not confirmation of receipt.\n\nThe following proposed actions still need your confirmation. Please review them before replying.\n\nORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\nOperation ID: OP-d0656a0ef8bc\nOrder: #W8770097 (status: pending)\nItems in this entire order: Office Chair\nReason: ordered by mistake\nRefund amount: $544.29 to the original payment methods\nThis proposed action has not been carried out. Reply with an explicit confirmation, such as "Yes, please proceed", to carry out exactly these details.',
      modelCalls: 1,
      writes: ["#W5183325"],
      orders: [
        {
          order: "#W5183325",
          status: "cancelled",
          refund: 316.6,
          operation: "OP-179ee744c1a3",
          actionStatus: "consumed",
        },
        {
          order: "#W8770097",
          status: "pending",
          refund: 0,
          operation: "OP-d0656a0ef8bc",
          actionStatus: "displayed",
        },
      ],
    },
    {
      turn: 3,
      message: "No. Keep order #W8770097. I don't want to cancel it anymore.",
      response: "I withdrew the proposal. What would you like to do instead?",
      modelCalls: 0,
      writes: [],
      orders: [
        {
          order: "#W5183325",
          status: "cancelled",
          refund: 316.6,
          operation: "OP-179ee744c1a3",
          actionStatus: "consumed",
        },
        {
          order: "#W8770097",
          status: "pending",
          refund: 0,
          operation: "OP-d0656a0ef8bc",
          actionStatus: "cancelled",
        },
      ],
    },
  ],
};
