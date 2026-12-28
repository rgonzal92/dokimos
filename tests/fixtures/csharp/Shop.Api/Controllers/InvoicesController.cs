using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Shop.Application.Billing;

namespace Shop.Api.Controllers;

[Authorize]
[Route("api/billing/[controller]/[action]")]
public class InvoicesController(IInvoiceService invoices) : ControllerBase
{
    [HttpPost]
    public Task Send(SendInvoice input) => invoices.SendAsync(input);

    [HttpPost]
    public Task Export([FromServices] IExporter exporter) => exporter.RunAsync();
}
